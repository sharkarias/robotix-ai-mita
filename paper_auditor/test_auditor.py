from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from citations import validate_collection_citations, validate_dossier_citations
from ingest import ingest_paper_folder
from offline_reviewer import audit_paper_offline, build_collection_summary_offline
from run_review import discover_paper_folders, render_collection_markdown, render_dossier_markdown
from verify_data import run_deterministic_data_checks, run_script_checks


class LocalAuditorTests(unittest.TestCase):
    def test_collection_with_root_readme_discovers_subfolders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bundle"
            (root / "01_Paper_A" / "data").mkdir(parents=True)
            (root / "02_Paper_B" / "supplements").mkdir(parents=True)
            (root / "README.md").write_text("# Collection README\n", encoding="utf-8")

            found = discover_paper_folders(root)
            self.assertEqual([p.name for p in found], ["01_Paper_A", "02_Paper_B"])

    def test_unmatched_topic_with_number_stays_cannot_be_assessed(self) -> None:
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

    def test_row_and_topic_match_verifies_claim(self) -> None:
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
            checks = run_deterministic_data_checks(pdir)
            dossier = audit_paper_offline(manifest, checks)
            self.assertEqual(dossier.evidence_check[0].verdict, "Verified")

    def test_excerpt_and_collection_citation_validation(self) -> None:
        manifest = {
            "paper_id": "A_Alzheimers",
            "paper_pdf": {"path": "paper.pdf", "pages": [{"page": 1, "char_count": 30, "text": "We report APOE in cohort."}]},
            "supplements": {},
            "data_files": {},
            "text_and_code_files": {},
            "other_files": [],
        }
        d1 = audit_paper_offline(manifest, [])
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

    def test_run_code_temp_copy_execution(self) -> None:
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
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "04_R_Code_Paper"
            pdir.mkdir(parents=True)
            (pdir / "analysis.R").write_text("print('ok')\n", encoding="utf-8")

            with patch("verify_data.shutil.which", return_value=None):
                res = run_script_checks(pdir, execute=True)

            self.assertEqual(res[0]["status"], "could_not_run")
            self.assertIn("Rscript", res[0]["reason"])


if __name__ == "__main__":
    unittest.main()