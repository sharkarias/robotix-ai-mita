from __future__ import annotations

import re
from typing import Any

from schemas import (
    ASSESSMENT_SCOPE,
    AuthorQuestion,
    ClaimEvidence,
    CollectionSummary,
    Confidence,
    CrossPaperConflict,
    DataAndCodeCheck,
    PaperDossier,
    Recommendation,
    ReportingGaps,
    SharedDatasetGroup,
    Verdict,
)


_CLAIM_CUES = re.compile(
    r"\b(we show|we demonstrate|we found|we report|we observed|associated with|"
    r"predicts?|improves?|sensitivity|specificity|allele|mutation|survival|"
    r"transcriptomic|clusters?|risk)\b",
    re.IGNORECASE,
)
_RESULT_CUES = re.compile(
    r"\b(we found|we observed|we report|our results|results? show|"
    r"odds ratio|relative risk|c statistic|confidence interval|"
    r"reclassif(?:ied|ication)|increased by|decreased by|did not improve|"
    r"improved|predicted|conclusions?)\b",
    re.IGNORECASE,
)
_NONRESULT_CUES = re.compile(
    r"\b(hypothesis|we tested|we genotyped|we used|we constructed|we asked|"
    r"we calculated|we evaluated|background|introduction|methods)\b",
    re.IGNORECASE,
)

_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "were", "was",
    "are", "have", "has", "been", "into", "using", "used", "study", "patients",
    "group", "groups", "table", "figure", "data", "results", "show", "shown",
}


def _split_sentences(text: str) -> list[str]:
    """Split extracted text into nontrivial sentence candidates."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if len(s.strip()) > 25]


def _claim_candidate_score(text: str) -> int:
    """Prefer result-like statements over titles, background, and methods when capped."""
    score = 0
    if _RESULT_CUES.search(text):
        score += 4
    if re.search(r"\b\d+(?:\.\d+)?\b", text):
        score += 1
    if _NONRESULT_CUES.search(text):
        score -= 3
    if re.match(r"^\s*(?:original article|abstract background|introduction|methods?)\b", text, re.IGNORECASE):
        score -= 4
    return score


def _fit_summary_150_words(title: str, claims: list[str], data_checks: list[dict[str, Any]]) -> str:
    """Create the required short summary from the title and audit counts."""
    base = (
        f"Local offline audit of '{title}'. "
        f"Extracted {len(claims)} candidate claim(s) and checked {len(data_checks)} table/sheet source(s)."
    )
    if claims:
        base += f" Leading claim: {claims[0]}"
    words = base.split()
    if len(words) <= 150:
        return base
    return " ".join(words[:147]) + "..."


def _extract_claims_with_locations(
    manifest: dict[str, Any],
    limit: int | None = 5,
) -> list[tuple[str, str, str]]:
    """Find cue-matching sentences, optionally limiting their count."""
    if limit is not None and limit < 0:
        raise ValueError("Claim limit must be zero or a positive integer.")
    if limit == 0:
        limit = None

    candidates: list[tuple[str, str, str]] = []
    paper_pdf = manifest.get("paper_pdf") or {}
    for page_obj in paper_pdf.get("pages", []):
        page_num = page_obj.get("page", "?")
        for sent in _split_sentences(page_obj.get("text", "")):
            if _CLAIM_CUES.search(sent):
                candidates.append((sent[:280], "paper.pdf", f"page {page_num}"))

    if not candidates and paper_pdf.get("pages"):
        first_page = paper_pdf["pages"][0]
        fallback_sentences = _split_sentences(first_page.get("text", ""))
        if limit is not None:
            fallback_sentences = fallback_sentences[:limit]
        for sent in fallback_sentences:
            candidates.append((sent[:280], "paper.pdf", f"page {first_page.get('page', 1)}"))

    if limit is None or len(candidates) <= limit:
        return candidates

    ranked_indices = sorted(
        range(len(candidates)),
        key=lambda index: (-_claim_candidate_score(candidates[index][0]), index),
    )[:limit]
    selected_indices = set(ranked_indices)
    return [candidate for index, candidate in enumerate(candidates) if index in selected_indices]


def _claim_tokens(text: str) -> set[str]:
    """Normalize claim words for conservative matching against table labels."""
    return {
        tok.lower()
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_-]{2,}", text)
        if tok.lower() not in _STOPWORDS
    }


def _find_matching_table_row(
    claim_text: str,
    claim_numbers: list[float],
    data_checks: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], list[float]] | None:
    """
    Requires BOTH topical overlap (column names or row labels matching claim words)
    AND a numeric match against a numeric field in that specific row.
    """
    c_tokens = _claim_tokens(claim_text)
    if not claim_numbers or not c_tokens:
        return None

    for chk in data_checks:
        col_tokens = set()
        for col in chk.get("columns", []):
            col_tokens.update(_claim_tokens(str(col)))

        for row in chk.get("row_entries", []):
            row_tokens = set(col_tokens)
            for lbl in row.get("labels", []):
                row_tokens.update(_claim_tokens(str(lbl)))

            if not (c_tokens & row_tokens):
                continue

            matched_vals: list[float] = []
            for val in row.get("numeric_fields", {}).values():
                for cn in claim_numbers:
                    if abs(cn - float(val)) <= 1e-3:
                        matched_vals.append(float(val))

            if matched_vals:
                return chk, row, matched_vals

    return None


def audit_paper_offline(
    manifest: dict[str, Any],
    data_checks: list[dict[str, Any]],
    script_checks: list[dict[str, Any]] | None = None,
    max_claims: int = 5,
) -> PaperDossier:
    """Build an offline dossier, optionally limiting candidate claims per paper."""
    paper_id = manifest["paper_id"]
    title = paper_id.replace("_", " ")
    raw_claims = _extract_claims_with_locations(manifest, limit=max_claims)
    script_checks = script_checks or []

    main_claims = [c[0] for c in raw_claims] or [
        f"Primary findings reported in {paper_id} (no sentences matched claim cues automatically)."
    ]

    verified_items: list[str] = []
    failed_items: list[str] = []
    could_not_run_items: list[str] = []
    data_citations: list[dict[str, str]] = []

    for chk in data_checks:
        src = chk["source"]
        rows = chk["rows"]
        cols = len(chk["columns"])
        verified_items.append(f"Parsed {src} ({rows} rows, {cols} columns) and computed row/column summaries.")
        data_citations.append({
            "paper_id": paper_id,
            "file_path": chk["file_path"],
            "location": src,
            "excerpt": f"rows={rows}, cols={cols}",
        })

    for d_path, d_info in manifest.get("data_files", {}).items():
        if isinstance(d_info, dict) and d_info.get("status") == "could_not_run":
            msg = f"{d_path}: {d_info.get('reason', 'runtime unavailable')}"
            could_not_run_items.append(msg)
            data_citations.append({"paper_id": paper_id, "file_path": d_path, "location": d_path, "excerpt": msg})
        elif isinstance(d_info, dict) and d_info.get("status") == "failed":
            msg = f"{d_path}: {d_info.get('stderr') or d_info.get('error') or d_info.get('reason', 'inspection failed')}"
            failed_items.append(msg)
            data_citations.append({"paper_id": paper_id, "file_path": d_path, "location": d_path, "excerpt": msg[:160]})
        elif isinstance(d_info, dict) and d_info.get("status") == "ok":
            objs = d_info.get("inspection", {}).get("loaded_objects", [])
            msg = f"Inspected R dataset {d_path} (objects: {', '.join(objs) or 'none'})."
            verified_items.append(msg)
            data_citations.append({"paper_id": paper_id, "file_path": d_path, "location": d_path, "excerpt": msg[:160]})

    for sc in script_checks:
        s_file = sc["file"]
        status = sc["status"]
        if status == "passed":
            verified_items.append(f"Executed script {s_file} ({sc.get('command', '')}) in isolated temp copy with exit code 0.")
            data_citations.append({"paper_id": paper_id, "file_path": s_file, "location": s_file, "excerpt": "exit=0"})
        elif status == "failed":
            reason = sc.get("stderr") or sc.get("error") or sc.get("reason") or f"exit={sc.get('returncode')}"
            failed_items.append(f"Script {s_file} failed: {reason}")
            data_citations.append({"paper_id": paper_id, "file_path": s_file, "location": s_file, "excerpt": str(reason)[:160]})
        elif status == "could_not_run":
            reason = sc.get("reason", "runner unavailable")
            could_not_run_items.append(f"Script {s_file} could not run: {reason}")
            data_citations.append({"paper_id": paper_id, "file_path": s_file, "location": s_file, "excerpt": reason[:160]})
        else:
            could_not_run_items.append(f"Script {s_file} not executed ({sc.get('reason', 'disabled')}).")

    has_code = any(
        f.lower().endswith((".py", ".r", ".rmd", ".sh", ".m", ".jl"))
        for f in list(manifest.get("text_and_code_files", {}).keys()) + manifest.get("other_files", [])
    )
    evidence_check: list[ClaimEvidence] = []
    for idx, (claim_text, fpath, loc) in enumerate(raw_claims or [(main_claims[0], "paper.pdf", "page 1")], start=1):
        claim_numbers = [float(n) for n in re.findall(r"\b\d+(?:\.\d+)?\b", claim_text)]
        matched = _find_matching_table_row(claim_text, claim_numbers, data_checks)
        searched_sources = [
            str(chk.get("source") or chk.get("file_path"))
            for chk in data_checks
        ]

        verdict: Verdict = "Cannot be assessed"
        if searched_sources:
            rationale = (
                "No automatic row match was found in the inspected CSV/Excel sources. "
                "This does not establish that the claim is unsupported; PDF tables and scientific "
                "interpretation are outside this check."
            )
        else:
            rationale = (
                "No structured CSV/Excel rows were available for the automatic check. "
                "This does not establish that the claim is unsupported."
            )
        cites = [{"paper_id": paper_id, "file_path": fpath, "location": loc, "excerpt": claim_text[:160]}]

        if matched is not None:
            chk, row, matched_vals = matched
            verdict = "Verified"
            row_loc = f"{chk['source']}, row {row['row_number']}"
            rationale = (
                f"Automatic row match: topical terms and numeric values "
                f"({', '.join(str(v) for v in matched_vals[:4])}) matched in {row_loc}. "
                "The screen does not confirm every part of the claim or its scientific interpretation."
            )
            row_excerpt = " ".join(
                row.get("source_values", [])
                or [
                    *row.get("labels", []),
                    *(f"{name}={value}" for name, value in row.get("numeric_fields", {}).items()),
                ]
            )
            cites.append({
                "paper_id": paper_id,
                "file_path": chk["file_path"],
                "location": row_loc,
                "excerpt": row_excerpt,
            })

        evidence_check.append(
            ClaimEvidence(
                claim_number=idx,
                claim_text=claim_text,
                verdict=verdict,
                rationale=rationale,
                citations=cites,
                sources_checked=searched_sources,
            )
        )

    documented_problems: list[str] = []
    documented_problems.extend(failed_items)

    missing_information: list[str] = []
    if not manifest.get("data_files"):
        missing_information.append("No data files found in data/ directory.")
    if not has_code:
        missing_information.append("No recognized analysis code files were found in the inspected folder.")
    missing_information.extend(could_not_run_items)

    questions = [
        AuthorQuestion(
            question="Can you provide the analysis code or notebooks used to produce the reported tables and statistics, if available?",
            related_claim_or_gap="No analysis code was found in the inspected folder",
            citations=[],
        )
    ]

    if failed_items:
        rec: Recommendation = "Major revision"
        conf: Confidence = "Medium"
        rec_rationale = (
            "A script failed or a required reproduction artifact could not be used. "
            "This is a low-confidence screening flag, not an independent scientific judgment."
        )
    elif any(ev.verdict == "Verified" for ev in evidence_check):
        rec = "Minor revision"
        conf = "Low"
        rec_rationale = (
            "At least one claim matched row-level tabular values, but this heuristic does not validate "
            "the scientific result or reproduce the analysis."
        )
    else:
        rec = "Major revision"
        conf = "Low"
        rec_rationale = (
            "No claim matched the automatic row-level screen. This does not establish that claims are "
            "unsupported; manual review is needed. Treat this recommendation as a low-confidence "
            "screening flag, not a scientific judgment."
        )

    summary = _fit_summary_150_words(title, main_claims, data_checks)

    return PaperDossier(
        paper_id=paper_id,
        title=title,
        summary=summary,
        assessment_scope=ASSESSMENT_SCOPE,
        main_claims=main_claims,
        evidence_check=evidence_check,
        data_and_code_check=DataAndCodeCheck(
            verified=verified_items,
            failed=failed_items,
            could_not_run=could_not_run_items,
            citations=data_citations,
        ),
        reporting_gaps=ReportingGaps(
            documented_problems=documented_problems,
            missing_information=missing_information,
        ),
        questions_for_authors=questions,
        recommendation=rec,
        confidence=conf,
        recommendation_rationale=rec_rationale,
        excluded_assessment_sources=[
            f"{item['path']} (excluded: {item['category']})"
            for item in manifest.get("excluded_assessment_sources", [])
        ],
    )


def build_collection_summary_offline(
    dossiers: list[PaperDossier],
    manifests: list[dict[str, Any]] | None = None,
) -> CollectionSummary:
    """Summarize simple shared-cohort and recommendation signals across dossiers."""
    manifests = manifests or []
    shared_groups: list[SharedDatasetGroup] = []
    conflicts: list[CrossPaperConflict] = []

    cohort_tokens = {
        "alzheimer": "Alzheimer's disease studies",
        "apoe": "APOE genetics studies",
        "uk biobank": "UK Biobank",
        "framingham": "Framingham Heart Study",
        "rosmap": "ROSMAP",
        "tcga": "TCGA",
    }

    for token, label in cohort_tokens.items():
        matched_papers: list[str] = []
        cites: list[dict[str, str]] = []
        for d, m in zip(dossiers, manifests):
            pages = (m.get("paper_pdf") or {}).get("pages", [])
            matched_page = None
            for p in pages:
                if token in (p.get("text") or "").lower():
                    matched_page = p
                    break
            if matched_page is not None:
                matched_papers.append(d.paper_id)
                cites.append({
                    "paper_id": d.paper_id,
                    "file_path": "paper.pdf",
                    "location": f"page {matched_page.get('page', 1)}",
                })
        if len(matched_papers) >= 2:
            shared_groups.append(
                SharedDatasetGroup(
                    dataset_or_cohort=label,
                    papers_involved=matched_papers,
                    evidence_and_notes=f"Term '{token}' appears across {len(matched_papers)} papers; verify exact cohort/sample overlap.",
                    citations=cites,
                )
            )

    recs = {d.paper_id: d.recommendation for d in dossiers}
    if len(set(recs.values())) > 1:
        conflicts.append(
            CrossPaperConflict(
                topic="Uneven evidence and revision readiness across collection",
                papers_involved=[d.paper_id for d in dossiers],
                description="Dossiers yield different recommendations due to uneven availability of data tables and scripts.",
                citations=[],
            )
        )

    needed = [
        "Complete analysis scripts and raw/processed datasets to verify every statistical claim end-to-end.",
        "Manual verification of candidate shared cohorts against each paper's own text and cited sources.",
    ]

    return CollectionSummary(
        conflicting_findings=conflicts,
        shared_data_studies=shared_groups,
        further_evidence_needed=needed,
    )