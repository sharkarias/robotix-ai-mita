from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd


EXECUTABLE_RUNNERS: dict[str, list[str]] = {
    ".py": [sys.executable],
    ".r": ["Rscript", "--vanilla"],
}


def run_deterministic_data_checks(paper_dir: Path) -> list[dict[str, Any]]:
    """Compute table summaries and row-level values for supported data files."""
    findings: list[dict[str, Any]] = []

    for file_path in sorted(paper_dir.rglob("*")):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(paper_dir).as_posix()
        suffix = file_path.suffix.lower()

        if suffix == ".csv":
            df = pd.read_csv(file_path)
            findings.append(_check_dataframe(rel, sheet_name=None, df=df))
        elif suffix in {".xlsx", ".xls"}:
            excel = pd.ExcelFile(file_path)
            for sheet in excel.sheet_names:
                df = excel.parse(sheet)
                findings.append(_check_dataframe(rel, sheet_name=str(sheet), df=df))

    return findings


def run_script_checks(paper_dir: Path, execute: bool = False, timeout_sec: int = 20) -> list[dict[str, Any]]:
    """
    Discover analysis scripts and optionally run temporary copies with a minimal environment.

    The temporary directory and reduced environment are not an OS or VM sandbox.
    """
    results: list[dict[str, Any]] = []
    scripts = sorted(
        p for p in paper_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in EXECUTABLE_RUNNERS
    )

    # Minimal environment: avoids leaking user/shell environment variables
    minimal_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONIOENCODING": "utf-8",
        "LC_ALL": "C.UTF-8",
    }

    with tempfile.TemporaryDirectory(prefix="paper_audit_exec_") as tmp_dir:
        sandbox_root = Path(tmp_dir)
        if execute and scripts:
            shutil.copytree(paper_dir, sandbox_root / "workspace", dirs_exist_ok=True)

        for script_path in scripts:
            rel = script_path.relative_to(paper_dir).as_posix()
            suffix = script_path.suffix.lower()
            runner_prefix = EXECUTABLE_RUNNERS[suffix]
            binary = runner_prefix[0] if suffix == ".py" else shutil.which(runner_prefix[0])

            if not execute:
                results.append({
                    "file": rel,
                    "status": "not_executed",
                    "reason": "Script execution disabled (pass --run-code to run in a temp copy).",
                })
                continue

            if not binary:
                results.append({
                    "file": rel,
                    "status": "could_not_run",
                    "reason": f"Interpreter '{runner_prefix[0]}' not found in PATH.",
                })
                continue

            copied_script = sandbox_root / "workspace" / rel
            cmd = [binary, *runner_prefix[1:], str(copied_script)]
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(copied_script.parent),
                    env=minimal_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    check=False,
                )
                results.append({
                    "file": rel,
                    "status": "passed" if proc.returncode == 0 else "failed",
                    "command": " ".join(cmd),
                    "execution_mode": "temp_copy_minimal_env",
                    "returncode": proc.returncode,
                    "stdout": proc.stdout.strip()[:1500],
                    "stderr": proc.stderr.strip()[:1500],
                })
            except subprocess.TimeoutExpired:
                results.append({
                    "file": rel,
                    "status": "failed",
                    "command": " ".join(cmd),
                    "reason": f"Timed out after {timeout_sec}s.",
                })
            except Exception as exc:
                results.append({
                    "file": rel,
                    "status": "failed",
                    "command": " ".join(cmd),
                    "error": str(exc),
                })

    return results


def _check_dataframe(rel_path: str, sheet_name: str | None, df: pd.DataFrame) -> dict[str, Any]:
    """Summarize one table and retain a bounded set of rows for claim matching."""
    loc = f"{rel_path}" if sheet_name is None else f"{rel_path} [sheet: {sheet_name}]"
    numeric_cols = df.select_dtypes(include="number").columns.tolist()
    summary_stats: dict[str, Any] = {}
    row_entries: list[dict[str, Any]] = []

    for col in numeric_cols:
        series = df[col].dropna()
        if len(series) > 0:
            summary_stats[str(col)] = {
                "non_null_count": int(series.count()),
                "null_count": int(df[col].isna().sum()),
                "sum": float(series.sum()),
                "min": float(series.min()),
                "max": float(series.max()),
            }

    source_records = df.to_dict(orient="records")
    for row_index, (r_idx, row) in enumerate(df.iterrows()):
        nums: dict[str, float] = {}
        labels: list[str] = []
        for col in df.columns:
            val = row[col]
            if pd.isna(val):
                continue
            if str(col) in numeric_cols:
                try:
                    nums[str(col)] = float(val)
                except (ValueError, TypeError):
                    pass
            else:
                labels.append(str(val))
        row_entries.append({
            "row_number": int(r_idx) + 1,
            "labels": labels[:8],
            "numeric_fields": nums,
            "source_values": [
                f"{column}={value}"
                for column, value in source_records[row_index].items()
            ],
        })

    ratio_checks: list[dict[str, Any]] = []
    for i, c1 in enumerate(numeric_cols):
        for c2 in numeric_cols[i + 1 :]:
            s1, s2 = df[c1], df[c2]
            valid = s1.notna() & s2.notna() & (s2 != 0)
            if valid.sum() > 0 and (s1[valid] <= s2[valid]).all():
                ratios = (s1[valid] / s2[valid]).round(4).tolist()[:10]
                ratio_checks.append({
                    "numerator_col": str(c1),
                    "denominator_col": str(c2),
                    "sample_ratios": ratios,
                })

    return {
        "source": loc,
        "file_path": rel_path,
        "sheet_name": sheet_name,
        "rows": int(len(df)),
        "columns": [str(c) for c in df.columns],
        "numeric_summaries": summary_stats,
        "bounded_ratio_samples": ratio_checks[:10],
        "row_entries": row_entries[:200],
    }