from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd
from pypdf import PdfReader


CODE_OR_TEXT_EXTS = {
    ".py", ".r", ".rmd", ".rd", ".txt", ".md", ".sh", ".json", ".yaml", ".yml", ".csv"
}
MAX_TEXT_FILE_BYTES = 200_000
_ASSESSMENT_PATH_MARKERS = (
    (re.compile(r"(?:^|[/_.\-\s])(?:correction|corrigendum|erratum|errata)(?:$|[/_.\-\s])"), "correction or erratum"),
    (re.compile(r"(?:^|[/_.\-\s])retractions?(?:$|[/_.\-\s])"), "retraction notice"),
    (
        re.compile(
            r"(?:^|[/_.\-\s])(?:peer[_\-\s]?reviews?|reviewer[_\-\s]?(?:reports?|comments?|feedback|notes?)|"
            r"review[_\-\s]?(?:reports?|comments?|feedback|notes?))(?:$|[/_.\-\s])"
        ),
        "peer review",
    ),
    (re.compile(r"(?:^|[/_.\-\s])commentar(?:y|ies)(?:$|[/_.\-\s])"), "commentary"),
    (re.compile(r"(?:^|[/_.\-\s])replications?(?:$|[/_.\-\s])"), "replication study"),
    (re.compile(r"(?:^|[/_.\-\s])re[_\-\s]?analyses?(?:$|[/_.\-\s])"), "published re-analysis"),
)
_ASSESSMENT_TITLE_MARKERS = (
    (re.compile(r"^\s*(?:correction|corrigendum|erratum|errata)\b", re.IGNORECASE | re.MULTILINE), "correction or erratum"),
    (re.compile(r"^\s*(?:retraction|retracted)\b", re.IGNORECASE | re.MULTILINE), "retraction notice"),
    (
        re.compile(r"^\s*(?:peer review|reviewer[- ](?:report|comments?)|review[- ](?:report|comments?))\b", re.IGNORECASE | re.MULTILINE),
        "peer review",
    ),
    (re.compile(r"^\s*commentary\b", re.IGNORECASE | re.MULTILINE), "commentary"),
    (re.compile(r"^\s*replication\s+(?:study|of)\b", re.IGNORECASE | re.MULTILINE), "replication study"),
    (re.compile(r"^\s*re[- ]?analysis\s+(?:of|on)\b", re.IGNORECASE | re.MULTILINE), "published re-analysis"),
)


def _assessment_exclusion_reason(relative_path: str, opening_text: str = "") -> str | None:
    """Return a competition-rule exclusion category when a source looks prohibited."""
    normalized_path = relative_path.replace("\\", "/").lower()
    for pattern, reason in _ASSESSMENT_PATH_MARKERS:
        if pattern.search(normalized_path):
            return reason

    opening_lines = "\n".join(opening_text.splitlines()[:12])
    for pattern, reason in _ASSESSMENT_TITLE_MARKERS:
        if pattern.search(opening_lines):
            return reason
    return None


def _first_pdf_page_text(pdf_path: Path) -> str:
    """Read the first page only so assessment documents can be screened before ingestion."""
    reader = PdfReader(str(pdf_path))
    if not reader.pages:
        return ""
    return reader.pages[0].extract_text() or ""


def _try_ocr_page(pdf_path: Path, page_num: int) -> str:
    """OCR one page, raising an actionable error if optional OCR tools are missing."""
    try:
        from pdf2image import convert_from_path  # type: ignore
        import pytesseract  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "OCR was requested, but pytesseract and pdf2image must be installed."
        ) from exc

    images = convert_from_path(
        str(pdf_path),
        first_page=page_num,
        last_page=page_num,
        dpi=150,
    )
    if not images:
        return ""
    return pytesseract.image_to_string(images[0]) or ""


def extract_pdf_pages(pdf_path: Path, enable_ocr: bool = False) -> list[dict[str, Any]]:
    """Extract page-numbered text from a PDF and optionally OCR sparse pages."""
    reader = PdfReader(str(pdf_path))
    pages: list[dict[str, Any]] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        ocr_used = False
        if enable_ocr and len(text.strip()) < 40:
            ocr_text = _try_ocr_page(pdf_path, idx)
            if len(ocr_text.strip()) > len(text.strip()):
                text = ocr_text
                ocr_used = True
        pages.append({
            "page": idx,
            "char_count": len(text),
            "ocr_used": ocr_used,
            "text": text,
        })
    return pages


def read_tabular_file(file_path: Path) -> dict[str, Any]:
    """Read a CSV or workbook into a compact, row-limited manifest entry."""
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        df = pd.read_csv(file_path)
        records = df.to_dict(orient="records") if len(df) <= 500 else df.head(500).to_dict(orient="records")
        return {
            "format": "csv",
            "shape": list(df.shape),
            "columns": [str(c) for c in df.columns],
            "records": records,
        }
    if suffix in {".xlsx", ".xls"}:
        excel = pd.ExcelFile(file_path)
        sheets: dict[str, Any] = {}
        for sheet_name in excel.sheet_names:
            df = excel.parse(sheet_name)
            records = df.to_dict(orient="records") if len(df) <= 250 else df.head(250).to_dict(orient="records")
            sheets[str(sheet_name)] = {
                "shape": list(df.shape),
                "columns": [str(c) for c in df.columns],
                "records": records,
            }
        return {
            "format": suffix.lstrip("."),
            "sheet_names": [str(s) for s in excel.sheet_names],
            "sheets": sheets,
        }
    raise ValueError(f"Unsupported tabular format: {file_path}")


def inspect_rda_file(rda_path: Path) -> dict[str, Any]:
    """Summarize objects in an R data file when Rscript is available."""
    rscript = shutil.which("Rscript")
    if not rscript:
        return {
            "status": "could_not_run",
            "reason": "Rscript not found in PATH",
            "file": str(rda_path),
        }

    r_code = """
    args <- commandArgs(trailingOnly = TRUE)
    env <- new.env()
    objs <- load(args[1], envir = env)
    out <- list(loaded_objects = objs, summaries = list())
    for (nm in objs) {
      val <- env[[nm]]
      info <- list(class = class(val), typeof = typeof(val))
      if (!is.null(dim(val))) {
        info$dim <- dim(val)
        info$colnames <- head(colnames(val), 30)
      } else if (is.list(val)) {
        info$length <- length(val)
        info$names <- head(names(val), 30)
      } else if (is.atomic(val)) {
        info$length <- length(val)
        info$head <- head(val, 10)
      }
      out$summaries[[nm]] <- info
    }
    if (requireNamespace("jsonlite", quietly = TRUE)) {
      cat(jsonlite::toJSON(out, auto_unbox = TRUE, null = "null"))
    } else {
      dput(out)
    }
    """
    try:
        proc = subprocess.run(
            [rscript, "--vanilla", "-e", r_code, str(rda_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            return {
                "status": "failed",
                "returncode": proc.returncode,
                "stderr": proc.stderr.strip()[:1000],
            }
        raw = proc.stdout.strip()
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw_output": raw[:1500]}
        return {"status": "ok", "inspection": parsed}
    except subprocess.TimeoutExpired:
        return {"status": "failed", "reason": "Rscript timed out after 30s"}
    except Exception as exc:
        return {"status": "failed", "error": str(exc)}


def ingest_paper_folder(paper_dir: Path, enable_ocr: bool = False) -> dict[str, Any]:
    """Collect permitted paper-folder sources into the manifest used by the audit."""
    paper_id = paper_dir.name
    manifest: dict[str, Any] = {
        "paper_id": paper_id,
        "folder": str(paper_dir),
        "readme": None,
        "paper_pdf": None,
        "supplements": {},
        "data_files": {},
        "text_and_code_files": {},
        "other_files": [],
        "excluded_assessment_sources": [],
    }

    readme_path = paper_dir / "README.md"
    if readme_path.exists():
        manifest["readme"] = readme_path.read_text(encoding="utf-8", errors="replace")

    paper_pdf = paper_dir / "paper.pdf"
    if paper_pdf.exists():
        manifest["paper_pdf"] = {
            "path": "paper.pdf",
            "pages": extract_pdf_pages(paper_pdf, enable_ocr=enable_ocr),
        }

    for sub_file in sorted(paper_dir.rglob("*")):
        if not sub_file.is_file():
            continue
        rel = sub_file.relative_to(paper_dir).as_posix()
        if rel in {"README.md", "paper.pdf"}:
            continue

        exclusion_reason = _assessment_exclusion_reason(rel)
        if exclusion_reason:
            manifest["excluded_assessment_sources"].append({
                "path": rel,
                "category": exclusion_reason,
            })
            continue

        suffix = sub_file.suffix.lower()
        if rel.startswith("supplements/") and suffix == ".pdf":
            exclusion_reason = _assessment_exclusion_reason(rel, _first_pdf_page_text(sub_file))
            if exclusion_reason:
                manifest["excluded_assessment_sources"].append({
                    "path": rel,
                    "category": exclusion_reason,
                })
                continue
            manifest["supplements"][rel] = {
                "path": rel,
                "pages": extract_pdf_pages(sub_file, enable_ocr=enable_ocr),
            }
        elif suffix in {".csv", ".xlsx", ".xls"}:
            try:
                manifest["data_files"][rel] = read_tabular_file(sub_file)
            except Exception as exc:
                manifest["data_files"][rel] = {"format": "error", "error": str(exc)}
        elif suffix == ".rda":
            manifest["data_files"][rel] = inspect_rda_file(sub_file)
        elif suffix in CODE_OR_TEXT_EXTS or sub_file.name in {"DESCRIPTION", "LICENSE"}:
            size = sub_file.stat().st_size
            content = sub_file.read_text(encoding="utf-8", errors="replace")
            exclusion_reason = _assessment_exclusion_reason(rel, content[:4000])
            if exclusion_reason:
                manifest["excluded_assessment_sources"].append({
                    "path": rel,
                    "category": exclusion_reason,
                })
                continue
            manifest["text_and_code_files"][rel] = {
                "size_bytes": size,
                "truncated": size > MAX_TEXT_FILE_BYTES,
                "content": content[:MAX_TEXT_FILE_BYTES],
            }
        else:
            manifest["other_files"].append(rel)

    return manifest