from __future__ import annotations

import json
import re
from typing import Any

from schemas import CollectionSummary, PaperDossier


def _score_page_relevance(text: str) -> int:
    score = 0
    lower = text.lower()
    for kw in ("table", "figure", "p =", "p<", "sensitivity", "specificity", "hazard", "odds", "survival", "correction"):
        if kw in lower:
            score += 2
    score += min(len(re.findall(r"\b\d+(?:\.\d+)?%?\b", text)), 10)
    return score


def _build_compact_context(
    manifest: dict[str, Any],
    data_checks: list[dict[str, Any]],
    script_checks: list[dict[str, Any]] | None = None,
    max_chars: int = 110000,
) -> str:
    payload: dict[str, Any] = {
        "paper_id": manifest["paper_id"],
        "readme": manifest.get("readme"),
        "other_files": manifest.get("other_files", []),
        "deterministic_data_checks": data_checks,
        "script_checks": script_checks or [],
        "text_and_code_files": manifest.get("text_and_code_files", {}),
        "paper_pages": [],
        "supplement_pages": [],
        "tabular_previews": {},
    }

    if manifest.get("paper_pdf"):
        for p in manifest["paper_pdf"]["pages"]:
            payload["paper_pages"].append({
                "page": p["page"],
                "text": p["text"],
            })

    for supp_path, supp_info in manifest.get("supplements", {}).items():
        for p in supp_info.get("pages", []):
            payload["supplement_pages"].append({
                "file": supp_path,
                "page": p["page"],
                "text": p["text"],
            })

    for d_path, d_info in manifest.get("data_files", {}).items():
        if d_info.get("format") == "csv":
            payload["tabular_previews"][d_path] = {
                "columns": d_info.get("columns"),
                "shape": d_info.get("shape"),
                "head_records": d_info.get("head_records"),
            }
        elif d_info.get("format") in {"xlsx", "xls"}:
            sheets_compact = {}
            for s_name, s_info in d_info.get("sheets", {}).items():
                sheets_compact[s_name] = {
                    "shape": s_info.get("shape"),
                    "columns": s_info.get("columns"),
                    "head_records": s_info.get("head_records"),
                }
            payload["tabular_previews"][d_path] = {
                "sheet_names": d_info.get("sheet_names"),
                "sheets": sheets_compact,
            }
        else:
            payload["tabular_previews"][d_path] = d_info

    serialized = json.dumps(payload, default=str)
    if len(serialized) <= max_chars:
        return serialized

    # Drop lowest-relevance pages first while preserving page 1 and correction supplements
    supp_candidates = [
        (idx, p) for idx, p in enumerate(payload["supplement_pages"])
        if "correction" not in str(p.get("file", "")).lower()
    ]
    supp_candidates.sort(key=lambda item: _score_page_relevance(item[1].get("text", "")))
    drop_supp_indices = set()
    for idx, _ in supp_candidates:
        if len(serialized) <= max_chars:
            break
        drop_supp_indices.add(idx)
        temp = dict(payload)
        temp["supplement_pages"] = [p for i, p in enumerate(payload["supplement_pages"]) if i not in drop_supp_indices]
        serialized = json.dumps(temp, default=str)
    if drop_supp_indices:
        payload["supplement_pages"] = [p for i, p in enumerate(payload["supplement_pages"]) if i not in drop_supp_indices]

    paper_candidates = [
        (idx, p) for idx, p in enumerate(payload["paper_pages"])
        if p.get("page") != 1
    ]
    paper_candidates.sort(key=lambda item: _score_page_relevance(item[1].get("text", "")))
    drop_paper_indices = set()
    for idx, _ in paper_candidates:
        if len(serialized) <= max_chars:
            break
        drop_paper_indices.add(idx)
        temp = dict(payload)
        temp["paper_pages"] = [p for i, p in enumerate(payload["paper_pages"]) if i not in drop_paper_indices]
        serialized = json.dumps(temp, default=str)
    if drop_paper_indices:
        payload["paper_pages"] = [p for i, p in enumerate(payload["paper_pages"]) if i not in drop_paper_indices]

    serialized = json.dumps(payload, default=str)
    return serialized[:max_chars]


def audit_paper(
    manifest: dict[str, Any],
    data_checks: list[dict[str, Any]],
    script_checks: list[dict[str, Any]] | None = None,
    model: str = "gemini-2.5-pro",
) -> PaperDossier:
    from google import genai
    from google.genai import types

    client = genai.Client()
    context_str = _build_compact_context(manifest, data_checks, script_checks=script_checks)

    system_instruction = (
        "You are an exacting scientific peer-review auditor. "
        "Base every judgment strictly on the provided paper text, supplements, tabular data, code/text files, and deterministic checks. "
        "Never fabricate citations, page numbers, table/figure labels, or numbers. "
        "If evidence is missing or insufficient to confirm or refute a claim, use 'Cannot be assessed'. "
        "Keep 'summary' strictly to 150 words or fewer. "
        "Keep 'documented_problems' distinct from 'missing_information'."
    )

    prompt = (
        f"Review paper '{manifest['paper_id']}' and produce a complete PaperDossier.\n"
        "Use exact file_path values from the provided sources and include page numbers, table/figure names, or sheet names in location.\n\n"
        f"SOURCE BUNDLE:\n{context_str}"
    )

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=PaperDossier,
            temperature=0.1,
        ),
    )

    if not response.text:
        raise RuntimeError(f"Empty model response for {manifest['paper_id']}")

    return PaperDossier.model_validate_json(response.text)


def build_collection_summary(
    dossiers: list[PaperDossier],
    model: str = "gemini-2.5-pro",
) -> CollectionSummary:
    from google import genai
    from google.genai import types

    client = genai.Client()
    compact_dossiers = [d.model_dump() for d in dossiers]

    system_instruction = (
        "You are synthesizing a collection of scientific paper review dossiers. "
        "Identify conflicting findings across papers, studies that share the same underlying data/cohorts, "
        "and what further evidence is needed. Ground every point in the provided dossiers and their citations."
    )

    prompt = (
        "Synthesize the following paper review dossiers into a CollectionSummary:\n\n"
        f"{json.dumps(compact_dossiers, default=str)}"
    )

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=CollectionSummary,
            temperature=0.1,
        ),
    )

    if not response.text:
        raise RuntimeError("Empty model response for collection summary")

    return CollectionSummary.model_validate_json(response.text)


def validate_dossier_citations(dossier: PaperDossier, manifest: dict[str, Any], known_files: set[str]) -> list[str]:
    """Validates file paths, PDF page bounds, and Excel sheet references when present in location."""
    warnings: list[str] = []
    all_citations = []
    for item in dossier.evidence_check:
        all_citations.extend(item.citations)
    all_citations.extend(dossier.data_and_code_check.citations)
    for q in dossier.questions_for_authors:
        all_citations.extend(q.citations)

    pdf_page_counts: dict[str, int] = {}
    if manifest.get("paper_pdf"):
        pdf_page_counts["paper.pdf"] = len(manifest["paper_pdf"].get("pages", []))
    for spath, sinfo in manifest.get("supplements", {}).items():
        pdf_page_counts[spath] = len(sinfo.get("pages", []))

    excel_sheets: dict[str, list[str]] = {}
    for dpath, dinfo in manifest.get("data_files", {}).items():
        if isinstance(dinfo, dict) and "sheet_names" in dinfo:
            excel_sheets[dpath] = [str(s) for s in dinfo["sheet_names"]]

    for c in all_citations:
        normalized = c.file_path.lstrip("./")
        if normalized not in known_files:
            warnings.append(f"Unverified file_path in citation: '{c.file_path}' ({c.location})")
            continue

        if normalized in pdf_page_counts:
            max_p = pdf_page_counts[normalized]
            for m in re.findall(r"\bpage\s+(\d+)\b", c.location, flags=re.IGNORECASE):
                p_num = int(m)
                if p_num < 1 or p_num > max_p:
                    warnings.append(f"Out-of-range page {p_num} (max {max_p}) in '{normalized}' ({c.location})")

        if normalized in excel_sheets:
            for m in re.findall(r"\[sheet:\s*([^\]]+)\]", c.location, flags=re.IGNORECASE):
                sheet_ref = m.strip()
                if sheet_ref not in excel_sheets[normalized]:
                    warnings.append(f"Unknown sheet '{sheet_ref}' in '{normalized}' ({c.location})")

    return warnings


def validate_collection_citations(summary: CollectionSummary, known_files_by_paper: dict[str, set[str]]) -> list[str]:
    warnings: list[str] = []
    all_cites = []
    for item in summary.conflicting_findings:
        all_cites.extend(item.citations)
    for grp in summary.shared_data_studies:
        all_cites.extend(grp.citations)

    for c in all_cites:
        p_files = known_files_by_paper.get(c.paper_id)
        if p_files is None:
            warnings.append(f"Unknown paper_id '{c.paper_id}' in collection citation ({c.file_path}, {c.location})")
        elif c.file_path.lstrip("./") not in p_files:
            warnings.append(f"Unverified file_path '{c.file_path}' for {c.paper_id} ({c.location})")
    return warnings