from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from citations import validate_collection_citations, validate_dossier_citations
from ingest import _try_ocr_page, ingest_paper_folder
from offline_reviewer import audit_paper_offline, build_collection_summary_offline
from run_review import discover_paper_folders, render_collection_markdown, render_dossier_markdown
from verify_data import run_deterministic_data_checks, run_script_checks


class LocalAuditorTests(unittest.TestCase):
    """Exercise the CLI's core ingestion, review, citation, and script behavior."""

    def test_collection_with_root_readme_discovers_subfolders(self) -> None:
        """Ensure a collection README does not hide its paper subfolders."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bundle"
            (root / "01_Paper_A" / "data").mkdir(parents=True)
            (root / "02_Paper_B" / "supplements").mkdir(parents=True)
            (root / "README.md").write_text("# Collection README\n", encoding="utf-8")

            found = discover_paper_folders(root)
            self.assertEqual([p.name for p in found], ["01_Paper_A", "02_Paper_B"])

    def test_unmatched_topic_with_number_stays_cannot_be_assessed(self) -> None:
        """Avoid treating a coincidental number as evidence for an unrelated claim."""
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "01_Sample_Paper"
            (pdir / "data").mkdir(parents=True)
            (pdir / "data" / "vals.csv").write_text("unrelated_col,val\nfoo,73.4\n", encoding="utf-8")

            manifest = {
                "paper_id": "01_Sample_Paper",
                "paper_pdf": {
                    "path": "paper.pdf",
                    "pages": [{"page": 1, "char_count": 120, "text": "We report a sensitivity of 73.4% in the cohort."}],
                },
                "supplements": {},
                "data_files": {},
                "text_and_code_files": {},
                "other_files": [],
            }
            checks = run_deterministic_data_checks(pdir)
            dossier = audit_paper_offline(manifest, checks)
            self.assertEqual(dossier.evidence_check[0].verdict, "Cannot be assessed")
            self.assertIn("not establish that the claim is unsupported", dossier.evidence_check[0].rationale)
            self.assertEqual(dossier.evidence_check[0].sources_checked, ["data/vals.csv"])

    def test_row_and_topic_match_verifies_claim(self) -> None:
        """Verify a claim only when a matching topic and number share a data row."""
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "02_Matched_Paper"
            (pdir / "data").mkdir(parents=True)
            (pdir / "data" / "vals.csv").write_text("biomarker,sensitivity\npanel_a,73.4\n", encoding="utf-8")

            manifest = {
                "paper_id": "02_Matched_Paper",
                "paper_pdf": {
                    "path": "paper.pdf",
                    "pages": [{"page": 1, "char_count": 120, "text": "We report a sensitivity of 73.4 for panel_a."}],
                },
                "supplements": {},
                "data_files": {},
                "text_and_code_files": {},
                "other_files": [],
            }
            manifest["data_files"] = ingest_paper_folder(pdir)["data_files"]
            checks = run_deterministic_data_checks(pdir)
            dossier = audit_paper_offline(manifest, checks)
            self.assertEqual(dossier.evidence_check[0].verdict, "Verified")
            self.assertEqual(dossier.evidence_check[0].sources_checked, ["data/vals.csv"])
            self.assertEqual(dossier.evidence_check[0].citations[1].location, "data/vals.csv, row 1")
            self.assertEqual(
                dossier.evidence_check[0].citations[1].excerpt,
                "biomarker=panel_a sensitivity=73.4",
            )
            self.assertIn("does not confirm every part", dossier.evidence_check[0].rationale)
            self.assertEqual(
                validate_dossier_citations(dossier, manifest, {"paper.pdf", "data/vals.csv"}),
                [],
            )

    def test_claim_count_can_be_limited_or_unlimited(self) -> None:
        """Respect a requested claim cap and allow zero to mean unlimited."""
        sentences = [
            f"We show result group {number} is associated with cancer risk in this cohort."
            for number in range(1, 8)
        ]
        manifest = {
            "paper_id": "Claim_Limit_Test",
            "paper_pdf": {
                "pages": [{"page": 1, "text": " ".join(sentences)}],
            },
            "supplements": {},
            "data_files": {},
            "text_and_code_files": {},
            "other_files": [],
        }

        limited = audit_paper_offline(manifest, [], max_claims=3)
        unlimited = audit_paper_offline(manifest, [], max_claims=0)
        default = audit_paper_offline(manifest, [])

        self.assertEqual(len(limited.evidence_check), 3)
        self.assertEqual(len(unlimited.evidence_check), 7)
        self.assertEqual(len(default.evidence_check), 5)
        with self.assertRaisesRegex(ValueError, "Claim limit"):
            audit_paper_offline(manifest, [], max_claims=-1)

    def test_claim_limit_prioritizes_result_like_sentences(self) -> None:
        """Prefer result-style evidence over method descriptions when applying a cap."""
        manifest = {
            "paper_id": "Claim_Ranking_Test",
            "paper_pdf": {
                "pages": [{
                    "page": 1,
                    "text": (
                        "We used a risk score for 18 loci in this cohort. "
                        "The odds ratio was 1.12, showing an increased risk of disease."
                    ),
                }],
            },
            "supplements": {},
            "data_files": {},
            "text_and_code_files": {},
            "other_files": [],
        }

        dossier = audit_paper_offline(manifest, [], max_claims=1)

        self.assertIn("odds ratio", dossier.evidence_check[0].claim_text)

    def test_excerpt_and_collection_citation_validation(self) -> None:
        """Check citation excerpts, collection references, and rendered warnings."""
        manifest = {
            "paper_id": "A_Alzheimers",
            "paper_pdf": {"path": "paper.pdf", "pages": [{"page": 1, "char_count": 30, "text": "We report APOE in cohort."}]},
            "supplements": {},
            "data_files": {},
            "text_and_code_files": {},
            "other_files": [],
        }
        d1 = audit_paper_offline(manifest, [])
        self.assertEqual(d1.questions_for_authors[0].citations, [])
        rendered = render_dossier_markdown(d1, [])
        self.assertIn("Assessment Scope", rendered)
        self.assertIn("folder inventory; no direct paper citation", rendered)
        self.assertIn("not evidence that the claim lacks support", rendered)
        d2 = audit_paper_offline(
            {
                "paper_id": "B_Alzheimers",
                "paper_pdf": {"path": "paper.pdf", "pages": [{"page": 1, "char_count": 30, "text": "We show APOE results."}]},
                "supplements": {},
                "data_files": {},
                "text_and_code_files": {},
                "other_files": [],
            },
            [],
        )
        summary = build_collection_summary_offline([d1, d2], manifests=[manifest, d2_manifest := {
            "paper_id": "B_Alzheimers",
            "paper_pdf": {"path": "paper.pdf", "pages": [{"page": 1, "char_count": 30, "text": "We show APOE results."}]},
        }])
        warnings = validate_collection_citations(
            summary,
            {"A_Alzheimers": manifest, "B_Alzheimers": d2_manifest},
            {"A_Alzheimers": {"paper.pdf"}, "B_Alzheimers": {"paper.pdf"}},
        )
        self.assertEqual(warnings, [])
        self.assertIn("## Studies Sharing the Same Data", render_collection_markdown(summary, warnings))

        # Bad excerpt should warn
        bad_dossier = audit_paper_offline(manifest, [])
        bad_dossier.evidence_check[0].citations[0].excerpt = "nonexistent quote that is not in pdf"
        bad_warns = validate_dossier_citations(bad_dossier, manifest, {"paper.pdf"})
        self.assertTrue(any("Excerpt not found" in w for w in bad_warns))
        self.assertIn("## Data and Code Check", render_dossier_markdown(bad_dossier, bad_warns))

    def test_ingestion_excludes_correction_and_peer_review_sources(self) -> None:
        """Keep likely prohibited assessments out of the ingested source manifest."""
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "05_Assessment_Filter"
            (pdir / "supplements").mkdir(parents=True)
            (pdir / "supplements" / "correction.pdf").write_bytes(b"not parsed")
            (pdir / "peer_review.txt").write_text("Reviewer feedback", encoding="utf-8")
            (pdir / "supplements" / "appendix.txt").write_text(
                "Correction to: The Example Paper\nThis document contains an update.",
                encoding="utf-8",
            )

            manifest = ingest_paper_folder(pdir)

            self.assertEqual(manifest["supplements"], {})
            self.assertEqual(manifest["text_and_code_files"], {})
            self.assertEqual(
                {item["path"] for item in manifest["excluded_assessment_sources"]},
                {
                    "supplements/correction.pdf",
                    "peer_review.txt",
                    "supplements/appendix.txt",
                },
            )

    def test_excluded_correction_does_not_change_offline_recommendation(self) -> None:
        """Ensure excluded correction metadata does not affect the offline verdict."""
        manifest = {
            "paper_id": "06_No_Correction_Evidence",
            "paper_pdf": {
                "path": "paper.pdf",
                "pages": [{"page": 1, "char_count": 80, "text": "The reported risk was 23.4 in this study."}],
            },
            "supplements": {},
            "data_files": {},
            "text_and_code_files": {},
            "other_files": [],
            "excluded_assessment_sources": [
                {"path": "supplements/correction.pdf", "category": "correction or erratum"},
            ],
        }

        dossier = audit_paper_offline(manifest, [])

        self.assertNotIn("correction", dossier.recommendation_rationale.lower())
        self.assertTrue(dossier.excluded_assessment_sources)
        self.assertIn("## Competition-Rule Exclusions", render_dossier_markdown(dossier, []))

    def test_run_code_temp_copy_execution(self) -> None:
        """Run an opted-in analysis script from a temporary copy."""
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "03_Code_Paper"
            pdir.mkdir(parents=True)
            script = pdir / "hello.py"
            script.write_text("print('ok')\n", encoding="utf-8")
            manifest = ingest_paper_folder(pdir)
            self.assertIn("hello.py", manifest["text_and_code_files"])
            res = run_script_checks(pdir, execute=True)
            self.assertEqual(res[0]["status"], "passed")

    def test_r_script_without_rscript_is_not_run_with_python(self) -> None:
        """Report unavailable R rather than attempting to execute R with Python."""
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "04_R_Code_Paper"
            pdir.mkdir(parents=True)
            (pdir / "analysis.R").write_text("print('ok')\n", encoding="utf-8")

            with patch("verify_data.shutil.which", return_value=None):
                res = run_script_checks(pdir, execute=True)

            self.assertEqual(res[0]["status"], "could_not_run")
            self.assertIn("Rscript", res[0]["reason"])

    def test_ocr_reports_missing_optional_dependencies(self) -> None:
        """Explain missing OCR packages instead of silently returning no text."""
        with patch.dict("sys.modules", {"pdf2image": None, "pytesseract": None}):
            with self.assertRaisesRegex(RuntimeError, "OCR was requested"):
                _try_ocr_page(Path("paper.pdf"), 1)


if __name__ == "__main__":
    unittest.main()