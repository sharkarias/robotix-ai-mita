from __future__ import annotations

import re
from typing import Any

from schemas import Citation, CollectionSummary, PaperDossier


def _source_corpus_for_file(manifest: dict[str, Any], rel_path: str) -> str:
    """Build the ingested text used to verify a citation excerpt."""
    parts: list[str] = []
    if rel_path == "paper.pdf" and manifest.get("paper_pdf"):
        for p in manifest["paper_pdf"].get("pages", []):
            parts.append(p.get("text", ""))
    elif rel_path in manifest.get("supplements", {}):
        for p in manifest["supplements"][rel_path].get("pages", []):
            parts.append(p.get("text", ""))
    elif rel_path in manifest.get("text_and_code_files", {}):
        parts.append(manifest["text_and_code_files"][rel_path].get("content", ""))
    elif rel_path in manifest.get("data_files", {}):
        dinfo = manifest["data_files"][rel_path]
        if isinstance(dinfo, dict):
            if dinfo.get("format") == "csv":
                parts.append(" ".join(dinfo.get("columns", [])))
                for rec in dinfo.get("records", []):
                    parts.append(" ".join(f"{k}={v}" for k, v in rec.items()))
            elif dinfo.get("format") in {"xlsx", "xls"}:
                for s_name, s_info in dinfo.get("sheets", {}).items():
                    parts.append(s_name)
                    parts.append(" ".join(s_info.get("columns", [])))
                    for rec in s_info.get("records", []):
                        parts.append(" ".join(f"{k}={v}" for k, v in rec.items()))
    return " ".join(parts)


def validate_single_citation(
    c: Citation,
    manifest: dict[str, Any],
    known_files: set[str],
) -> list[str]:
    """Check one citation's file, location bounds, and excerpt against source data."""
    warnings: list[str] = []
    normalized = c.file_path.lstrip("./")
    if normalized not in known_files:
        warnings.append(f"Unverified file_path '{c.file_path}' ({c.location})")
        return warnings

    pdf_page_counts: dict[str, int] = {}
    if manifest.get("paper_pdf"):
        pdf_page_counts["paper.pdf"] = len(manifest["paper_pdf"].get("pages", []))
    for spath, sinfo in manifest.get("supplements", {}).items():
        pdf_page_counts[spath] = len(sinfo.get("pages", []))

    if normalized in pdf_page_counts:
        max_p = pdf_page_counts[normalized]
        for m in re.findall(r"\bpage\s+(\d+)\b", c.location, flags=re.IGNORECASE):
            p_num = int(m)
            if p_num < 1 or p_num > max_p:
                warnings.append(f"Out-of-range page {p_num} (max {max_p}) in '{normalized}' ({c.location})")

    if normalized in manifest.get("data_files", {}):
        dinfo = manifest["data_files"][normalized]
        if isinstance(dinfo, dict) and "sheet_names" in dinfo:
            valid_sheets = {str(s) for s in dinfo["sheet_names"]}
            for m in re.findall(r"\[sheet:\s*([^\]]+)\]", c.location, flags=re.IGNORECASE):
                if m.strip() not in valid_sheets:
                    warnings.append(f"Unknown sheet '{m.strip()}' in '{normalized}' ({c.location})")

        for m in re.findall(r"\brow\s+(\d+)\b", c.location, flags=re.IGNORECASE):
            row_num = int(m)
            max_r = None
            if isinstance(dinfo, dict) and "shape" in dinfo:
                max_r = dinfo["shape"][0]
            elif isinstance(dinfo, dict) and "sheets" in dinfo:
                s_match = re.search(r"\[sheet:\s*([^\]]+)\]", c.location, flags=re.IGNORECASE)
                if s_match and s_match.group(1).strip() in dinfo["sheets"]:
                    max_r = dinfo["sheets"][s_match.group(1).strip()]["shape"][0]
            if max_r is not None and (row_num < 1 or row_num > max_r):
                warnings.append(f"Out-of-range row {row_num} (max {max_r}) in '{normalized}' ({c.location})")

    if c.excerpt:
        # Skip synthetic summary tags like "rows=10, cols=3"
        if not re.fullmatch(r"(rows=\d+,\s*cols=\d+|matched=\[.*\]|exit=\d+)", c.excerpt.strip()):
            corpus = _source_corpus_for_file(manifest, normalized)
            norm_corpus = re.sub(r"\s+", " ", corpus).lower()
            norm_excerpt = re.sub(r"\s+", " ", c.excerpt).strip().lower()
            if norm_corpus and len(norm_excerpt) >= 8 and norm_excerpt not in norm_corpus:
                warnings.append(f"Excerpt not found verbatim in '{normalized}' ({c.location}): '{c.excerpt[:80]}'")

    return warnings


def validate_dossier_citations(
    dossier: PaperDossier,
    manifest: dict[str, Any],
    known_files: set[str],
) -> list[str]:
    """Validate all citations attached to a paper dossier."""
    warnings: list[str] = []
    all_citations: list[Citation] = []
    for item in dossier.evidence_check:
        all_citations.extend(item.citations)
    all_citations.extend(dossier.data_and_code_check.citations)
    for q in dossier.questions_for_authors:
        all_citations.extend(q.citations)
    if dossier.ai_review is not None:
        for item in dossier.ai_review.claim_assessments:
            all_citations.extend(item.citations)
        for item in dossier.ai_review.concerns:
            all_citations.extend(item.citations)

    for c in all_citations:
        warnings.extend(validate_single_citation(c, manifest, known_files))
    return warnings


def validate_collection_citations(
    summary: CollectionSummary,
    manifests_by_paper: dict[str, dict[str, Any]],
    known_files_by_paper: dict[str, set[str]],
) -> list[str]:
    """Validate collection-summary citations against their corresponding papers."""
    warnings: list[str] = []
    all_cites: list[Citation] = []
    for item in summary.conflicting_findings:
        all_cites.extend(item.citations)
    for grp in summary.shared_data_studies:
        all_cites.extend(grp.citations)

    for c in all_cites:
        p_files = known_files_by_paper.get(c.paper_id)
        p_manifest = manifests_by_paper.get(c.paper_id)
        if p_files is None or p_manifest is None:
            warnings.append(f"Unknown paper_id '{c.paper_id}' in collection citation ({c.file_path}, {c.location})")
        else:
            for w in validate_single_citation(c, p_manifest, p_files):
                warnings.append(f"[{c.paper_id}] {w}")
    return warnings