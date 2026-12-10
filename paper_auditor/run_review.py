from __future__ import annotations

import argparse
import os
import time
from pathlib import Path
from typing import Any

from ai_reviewer import GeminiReviewError, review_paper_with_gemini
from citations import validate_collection_citations, validate_dossier_citations
from ingest import ingest_paper_folder
from offline_reviewer import audit_paper_offline, build_collection_summary_offline
from schemas import Citation, CollectionSummary, PaperDossier
from verify_data import run_deterministic_data_checks, run_script_checks


def _format_citations(citations: list[Citation]) -> str:
    """Render dossier citations as a compact Markdown string."""
    if not citations:
        return "None provided"
    return "; ".join(
        f"`{c.paper_id}:{c.file_path}` ({c.location})" + (f" — *\"{c.excerpt}\"*" if c.excerpt else "")
        for c in citations
    )


def render_dossier_markdown(dossier: PaperDossier, citation_warnings: list[str]) -> str:
    """Render one structured paper dossier and its validation warnings."""
    lines: list[str] = [
        f"# Review Dossier: {dossier.title} (`{dossier.paper_id}`)",
        "",
        "## Summary",
        dossier.summary,
        "",
        "## Assessment Scope",
        dossier.assessment_scope,
        "",
        "## Main Claims",
    ]
    for idx, claim in enumerate(dossier.main_claims, start=1):
        lines.append(f"{idx}. {claim}")

    lines.extend(["", "## Evidence Check"])
    for ev in dossier.evidence_check:
        if ev.verdict == "Verified":
            interpretation = (
                "The row-matching heuristic found topical overlap and at least one matching number; "
                "it did not verify every part of the claim."
            )
        elif ev.verdict == "Cannot be assessed":
            interpretation = (
                "No automatic match was found; this is not evidence that the claim lacks support. "
                "Manual review is needed."
            )
        else:
            interpretation = "Conflicting evidence was identified; review the cited source."
        lines.append(f"### Claim {ev.claim_number}: {ev.claim_text}")
        lines.append(f"- **Verdict:** {ev.verdict}")
        lines.append(f"- **What this means:** {interpretation}")
        lines.append(f"- **Rationale:** {ev.rationale}")
        lines.append(
            "- **Structured sources searched:** "
            + (", ".join(f"`{source}`" for source in ev.sources_checked) or "None")
        )
        lines.append(f"- **Citations:** {_format_citations(ev.citations)}")
        lines.append("")

    if dossier.ai_review is not None:
        review = dossier.ai_review
        lines.extend([
            "## AI-Assisted Evidence Review",
            (
                "> These are model-generated suggestions, not the offline verdicts or the official "
                "recommendation. Each displayed citation was checked against the supplied source text."
            ),
            "",
            f"- **Provider/model:** {review.provider} / `{review.model}`",
            f"- **Selected source excerpts:** {review.source_count}",
            f"- **Scope:** {review.scope_note}",
            (
                f"- **Token usage:** input {review.input_tokens if review.input_tokens is not None else 'not reported'}, "
                f"output {review.output_tokens if review.output_tokens is not None else 'not reported'}, "
                f"total {review.total_tokens if review.total_tokens is not None else 'not reported'}"
            ),
            "",
            "### Claim Suggestions",
        ])
        for item in review.claim_assessments:
            lines.extend([
                f"#### Claim {item.claim_number}: {item.status.replace('_', ' ').title()}",
                item.analysis,
                f"- **Validated evidence:** {_format_citations(item.citations)}",
                "",
            ])
        lines.append("### AI-Identified Concerns")
        if review.concerns:
            for item in review.concerns:
                lines.extend([
                    f"- **{item.concern}:** {item.explanation} "
                    f"*(Evidence: {_format_citations(item.citations)})*",
                ])
        else:
            lines.append("- No source-grounded concerns were returned.")
        if review.citation_warnings:
            lines.extend(["", "### Rejected AI Citations"])
            lines.extend([f"- {warning}" for warning in review.citation_warnings])

    lines.extend([
        "## Data and Code Check",
        f"- **Citations:** {_format_citations(dossier.data_and_code_check.citations)}",
        "### Verified",
    ])
    lines.extend([f"- {x}" for x in (dossier.data_and_code_check.verified or ["None verified"])])
    lines.extend(["", "### Failed"])
    lines.extend([f"- {x}" for x in (dossier.data_and_code_check.failed or ["None failed"])])
    lines.extend(["", "### Could Not Be Run"])
    lines.extend([f"- {x}" for x in (dossier.data_and_code_check.could_not_run or ["None"])])

    lines.extend([
        "",
        "## Concerns and Missing Information",
        "Findings below are based on inspected files or execution checks; they are not conclusions that a paper's claims are false.",
        "",
        "### Execution Findings",
    ])
    lines.extend([f"- {x}" for x in (dossier.reporting_gaps.documented_problems or ["None noted"])])
    lines.extend(["", "### Folder Inventory Findings"])
    lines.extend([f"- {x}" for x in (dossier.reporting_gaps.missing_information or ["None noted"])])

    lines.extend(["", "## Questions for the Authors"])
    if dossier.questions_for_authors:
        for q in dossier.questions_for_authors:
            lines.append(
                f"- **Regarding {q.related_claim_or_gap}:** {q.question} "
                f"*(Basis: {_format_citations(q.citations) if q.citations else 'folder inventory; no direct paper citation'})*"
            )
    else:
        lines.append("- None")

    lines.extend([
        "",
        "## Recommendation",
        f"- **Decision:** {dossier.recommendation}",
        f"- **Confidence:** {dossier.confidence}",
        f"- **Rationale:** {dossier.recommendation_rationale}",
    ])

    lines.extend(["", "## Competition-Rule Exclusions"])
    lines.extend(
        [f"- {source}" for source in dossier.excluded_assessment_sources]
        or ["- No likely prohibited assessment documents were detected."]
    )

    lines.extend([
        "",
        "## Run Metadata",
        f"- **Elapsed time:** {dossier.execution_time_seconds:.2f} seconds"
        if dossier.execution_time_seconds is not None else "- **Elapsed time:** Not recorded",
        f"- **Estimated API cost:** ${dossier.estimated_api_cost_usd:.4f}"
        if dossier.estimated_api_cost_usd is not None
        else (
            "- **Estimated API cost:** Not calculated; check current Gemini pricing."
            if dossier.ai_review is not None
            else "- **Estimated API cost:** Not recorded"
        ),
    ])

    if citation_warnings:
        lines.extend(["", "## Citation Guardrail Warnings"])
        lines.extend([f"- {w}" for w in citation_warnings])

    return "\n".join(lines) + "\n"


def render_collection_markdown(summary: CollectionSummary, warnings: list[str] | None = None) -> str:
    """Render a collection summary and any citation-validation warnings."""
    lines: list[str] = [
        "# Collection Summary",
        "",
        "## Conflicting Findings Across Papers",
    ]
    if summary.conflicting_findings:
        for item in summary.conflicting_findings:
            papers = ", ".join(f"`{p}`" for p in item.papers_involved)
            lines.append(
                f"- **{item.topic}** ({papers}): {item.description} "
                f"*(Citations: {_format_citations(item.citations)})*"
            )
    else:
        lines.append("- No cross-paper conflicts identified.")

    lines.extend(["", "## Studies Sharing the Same Data"])
    if summary.shared_data_studies:
        for grp in summary.shared_data_studies:
            papers = ", ".join(f"`{p}`" for p in grp.papers_involved)
            lines.append(
                f"- **{grp.dataset_or_cohort}** ({papers}): {grp.evidence_and_notes} "
                f"*(Citations: {_format_citations(grp.citations)})*"
            )
    else:
        lines.append("- No shared datasets/cohorts confirmed.")

    lines.extend(["", "## Further Evidence Needed"])
    lines.extend([f"- {req}" for req in (summary.further_evidence_needed or ["None specified."])])

    if warnings:
        lines.extend(["", "## Collection Citation Warnings"])
        lines.extend([f"- {w}" for w in warnings])

    return "\n".join(lines) + "\n"


def _looks_like_paper_folder(folder: Path) -> bool:
    """Return whether a directory has one of the expected paper-folder markers."""
    if not folder.is_dir():
        return False
    return (folder / "paper.pdf").exists() or (folder / "data").exists() or (folder / "supplements").exists()


def discover_paper_folders(target: Path) -> list[Path]:
    """
    Find paper folders, preferring child papers in collection directories.

    1. If target contains child paper folders (directly or under AI_Robotix_Hackathon_Papers/),
       return those child paper folders even if target has a root README.md.
    2. Otherwise, if target itself looks like a single paper folder, return [target].
    """
    if not target.exists():
        return []

    search_roots = [target]
    nested_bundle = target / "AI_Robotix_Hackathon_Papers"
    if nested_bundle.is_dir():
        search_roots.append(nested_bundle)

    child_papers: list[Path] = []
    for root in search_roots:
        for child in sorted(root.iterdir()):
            if _looks_like_paper_folder(child):
                child_papers.append(child)

    if child_papers:
        return child_papers

    if _looks_like_paper_folder(target):
        return [target]

    return []


def main() -> None:
    """Parse CLI options, audit every discovered paper, and write reports."""
    parser = argparse.ArgumentParser(description="Locally audit scientific papers, data, and supplements.")
    parser.add_argument("--input-dir", required=True, help="Path to a single paper folder or collection folder")
    parser.add_argument("--out-dir", required=True, help="Directory where dossiers and summary will be written")
    parser.add_argument(
        "--max-claims",
        type=int,
        default=5,
        metavar="N",
        help="Maximum candidate claims per paper (default: 5; use 0 for all cue matches)",
    )
    parser.add_argument(
        "--run-code",
        action="store_true",
        help="Run discovered .py/.R scripts inside a temporary copied folder with minimal env (not a VM sandbox)",
    )
    parser.add_argument(
        "--ocr",
        action="store_true",
        help="Attempt local OCR on low-text PDF pages if pytesseract and pdf2image are installed",
    )
    parser.add_argument(
        "--ai-assisted",
        action="store_true",
        help="Opt in to a Gemini review of selected source excerpts (requires GEMINI_API_KEY)",
    )
    parser.add_argument(
        "--gemini-model",
        default="gemini-4-hydrogen",
        help="Gemini model for --ai-assisted (default: gemini-4-hydrogen)",
    )
    args = parser.parse_args()
    if args.max_claims < 0:
        parser.error("--max-claims must be zero or a positive integer.")
    api_key = os.environ.get("GEMINI_API_KEY")
    if args.ai_assisted and not api_key:
        parser.error("--ai-assisted requires GEMINI_API_KEY to be set in the environment.")

    input_path = Path(args.input_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    paper_folders = discover_paper_folders(input_path)
    if not paper_folders:
        raise FileNotFoundError(f"No paper folders found under {input_path}")

    dossiers: list[PaperDossier] = []
    manifests: list[dict[str, Any]] = []
    manifests_by_paper: dict[str, dict[str, Any]] = {}
    known_files_by_paper: dict[str, set[str]] = {}

    for folder in paper_folders:
        t0 = time.perf_counter()
        manifest = ingest_paper_folder(folder, enable_ocr=args.ocr)
        data_checks = run_deterministic_data_checks(folder)
        script_checks = run_script_checks(folder, execute=args.run_code)
        dossier = audit_paper_offline(
            manifest,
            data_checks,
            script_checks=script_checks,
            max_claims=args.max_claims,
        )
        if args.ai_assisted:
            try:
                dossier.ai_review = review_paper_with_gemini(
                    dossier,
                    manifest,
                    data_checks,
                    api_key=api_key or "",
                    model=args.gemini_model,
                )
            except GeminiReviewError as exc:
                raise SystemExit(f"AI-assisted review failed for {dossier.paper_id}: {exc}") from exc
        elapsed = time.perf_counter() - t0
        dossier.execution_time_seconds = round(elapsed, 3)
        dossier.estimated_api_cost_usd = None if args.ai_assisted else 0.0

        known_files = {
            p.relative_to(folder).as_posix()
            for p in folder.rglob("*")
            if p.is_file()
        }
        known_files_by_paper[dossier.paper_id] = known_files
        manifests_by_paper[dossier.paper_id] = manifest
        warnings = validate_dossier_citations(dossier, manifest, known_files)

        paper_out = out_dir / dossier.paper_id
        paper_out.mkdir(parents=True, exist_ok=True)
        (paper_out / "dossier.json").write_text(dossier.model_dump_json(indent=2), encoding="utf-8")
        (paper_out / "dossier.md").write_text(render_dossier_markdown(dossier, warnings), encoding="utf-8")

        dossiers.append(dossier)
        manifests.append(manifest)
        token_summary = ""
        warning_count = len(warnings)
        if dossier.ai_review is not None:
            warning_count += len(dossier.ai_review.citation_warnings)
            input_tokens = dossier.ai_review.input_tokens
            output_tokens = dossier.ai_review.output_tokens
            if input_tokens is not None or output_tokens is not None:
                token_summary = (
                    f", Gemini tokens: {input_tokens if input_tokens is not None else '?'} in/"
                    f"{output_tokens if output_tokens is not None else '?'} out"
                )
        print(
            f"[{dossier.paper_id}] completed in {elapsed:.1f}s "
            f"(warnings: {warning_count}{token_summary})"
        )

    if len(dossiers) > 1:
        collection = build_collection_summary_offline(dossiers, manifests=manifests)
        coll_warnings = validate_collection_citations(collection, manifests_by_paper, known_files_by_paper)
        (out_dir / "collection_summary.json").write_text(collection.model_dump_json(indent=2), encoding="utf-8")
        (out_dir / "collection_summary.md").write_text(
            render_collection_markdown(collection, warnings=coll_warnings),
            encoding="utf-8",
        )
        print(f"Wrote collection summary to {out_dir} (warnings: {len(coll_warnings)})")


if __name__ == "__main__":
    main()