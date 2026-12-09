# Local Scientific Paper Audit Tool

This project creates a structured, source-linked audit dossier for each paper folder and a heuristic summary when auditing a collection. The current command-line workflow is **local and offline**: it does not call an AI model or require an API key. It combines PDF and data extraction with deterministic checks and rule-based claim matching.

> **Important:** This is an early audit aid, not an automated scientific referee. Its verdicts and recommendations are heuristic and require human review. See [Limitations](#limitations).

## Current Features

### Input discovery

- Accepts one paper folder or a collection folder.
- Finds direct child paper folders even when the collection root contains a `README.md`.
- Also recognizes collections nested under `AI_Robotix_Hackathon_Papers/`.
- A folder is considered a paper folder when it contains `paper.pdf`, `data/`, or `supplements/`.

### Paper and supplement ingestion

- Extracts text from `paper.pdf` and PDFs under `supplements/`, retaining physical PDF page numbers.
- Optionally attempts OCR on pages with fewer than 40 extracted characters with `--ocr`.
- Reads a paper folder's root `README.md`.
- Parses CSV, Excel (`.xlsx`), and legacy Excel (`.xls`) files. It records dimensions, columns, and up to 500 CSV rows or 250 rows per workbook sheet.
- Inspects `.rda` files when `Rscript` is available; `jsonlite` is needed for structured JSON output.
- Reads supported text/code files (`.py`, `.r`, `.rmd`, `.rd`, `.txt`, `.md`, `.sh`, `.json`, `.yaml`, `.yml`) up to 200 KB each. Other files are listed in the input manifest.

### Deterministic data and code checks

- Computes numeric-column counts, missing-value counts, sums, minimums, and maximums from CSV and Excel data.
- Calculates candidate bounded ratios between numeric columns.
- Builds row-level labels and numeric values for up to 200 rows per table/sheet to support claim matching.
- Detects `.py` and `.R` scripts. By default, scripts are **not executed** and are reported as not run.
- With `--run-code`, executes discovered scripts from a temporary copy, with a 20-second timeout per script. Python uses the active Python interpreter; R uses `Rscript`.

### Offline review dossiers

- Extracts up to five candidate claims using text cues from the paper PDF.
- Marks a claim `Verified` only when there is both topical word overlap with a table column/row label and a matching numeric value in that same row. Otherwise the offline reviewer uses `Cannot be assessed`; it does not currently assign `Contradicted`.
- Produces a validated `PaperDossier` with a summary capped at 150 words, evidence checks, data/code results, reporting gaps, author questions, and a recommendation.
- For multiple papers, writes a collection summary. Shared-cohort candidates come from a fixed list of terms (such as APOE, Alzheimer's, Framingham, ROSMAP, and TCGA). The current conflict summary reflects differences in dossier recommendations, not a full scientific comparison.

### Citation checks and reports

- Checks cited paths against files in each paper folder.
- Checks PDF page bounds, workbook sheet names, and tabular row bounds when these are present in a citation location.
- Checks excerpts against the ingested source text or table records when possible.
- Renders citation warnings in the Markdown dossier or collection summary.
- Writes both JSON and Markdown outputs.

## Project Files

```text
project_readme.md
paper_auditor/
├── citations.py         # Citation path, location, and excerpt checks
├── ingest.py            # PDF/OCR, table, text/code, and R-data ingestion
├── offline_reviewer.py  # Rule-based paper and collection reviews
├── requirements.txt     # Python dependencies
├── reviewer.py          # Gemini review helper functions (not called by current CLI)
├── run_review.py        # CLI, folder discovery, and Markdown/JSON output
├── schemas.py           # Pydantic dossier and collection-summary schemas
├── test_auditor.py      # Focused unit tests
└── verify_data.py       # Table statistics and optional script execution
```

`reviewer.py` contains Gemini API helper functions, but the current `run_review.py` CLI does not expose or call a Gemini backend. The supported CLI workflow described below is offline.

## Input Folder Layout

The CLI accepts a single paper folder or a collection folder containing paper subfolders:

```text
AI_Robotix_Hackathon_Papers/
├── README.md
├── 01_Meigs_2008_Type_2_Diabetes/
│   ├── README.md
│   ├── paper.pdf
│   ├── data/
│   │   ├── figure_1b_diabetes_incidence_counts.csv
│   │   └── table_3_model_discrimination.csv
│   └── supplements/
│       └── correction.pdf
├── 02_Cohen_2018_CancerSEEK/
│   ├── paper.pdf
│   └── data/
│       └── supplementary_tables_S1_to_S11.xlsx
└── ...
```

The primary manuscript must be named `paper.pdf`. Supplement PDFs are read from `supplements/`.

## Setup

Use Python 3.10 or later. From the repository root in Windows PowerShell:

```powershell
python -m pip install -r paper_auditor\requirements.txt
```

The default offline workflow requires no API key. Optional capabilities have extra requirements:

- **OCR:** install `pytesseract` and `pdf2image`, plus the local Tesseract OCR and Poppler tools required by those packages.
- **R data/script support:** install R and make `Rscript` available on `PATH`. `jsonlite` is recommended for readable `.rda` inspection results.

## Run the Auditor

Run these commands from the repository root (`C:\Users\maria\Downloads\robotix-mita` in this workspace).

### Audit a collection

```powershell
python paper_auditor\run_review.py --input-dir .\ai-robotix-hackathon\AI_Robotix_Hackathon_Papers --out-dir .\outputs
```

### Audit one paper

```powershell
python paper_auditor\run_review.py --input-dir .\ai-robotix-hackathon\AI_Robotix_Hackathon_Papers\01_Meigs_2008_Type_2_Diabetes --out-dir .\outputs
```

If the terminal is already in `paper_auditor`, use paths relative to that directory:

```powershell
python run_review.py --input-dir ..\ai-robotix-hackathon\AI_Robotix_Hackathon_Papers\01_Meigs_2008_Type_2_Diabetes --out-dir .\outputs
```

### Optional flags

- `--ocr` — attempt local OCR on low-text PDF pages.
- `--run-code` — execute discovered `.py` and `.R` scripts from a temporary copy.
- `--help` — show available command-line options.

Only use `--run-code` with scripts you trust. A temporary copy, minimal environment, and timeout do **not** make this a secure OS sandbox; scripts may still have access to resources available to the current user.

## Generated Outputs

For each paper, the output directory contains:

```text
outputs/
├── 01_Meigs_2008_Type_2_Diabetes/
│   ├── dossier.json
│   └── dossier.md
├── 02_Cohen_2018_CancerSEEK/
│   ├── dossier.json
│   └── dossier.md
├── ...
├── collection_summary.json
└── collection_summary.md
```

Each dossier includes:

- Summary and candidate main claims.
- Claim-by-claim verdict, rationale, and citations.
- Data/code results grouped as verified, failed, or could not be run.
- Documented problems, missing information, author questions, and a recommendation with confidence.
- Citation guardrail warnings, if validation finds a problem.

The collection summary is generated only when more than one paper is discovered.

## Run the Tests

From the repository root:

```powershell
python -m unittest discover -s paper_auditor -p "test*.py" -v
```

The tests cover collection discovery with a root README, conservative and row-matched offline verdicts, citation checks/rendering, Python script execution from a temporary copy, and behavior when `Rscript` is unavailable.

## Recent Implementation Updates

- Fixed collection-first discovery so a root README no longer causes a collection to be treated as one paper; nested `AI_Robotix_Hackathon_Papers/` collections are supported.
- Added local offline CLI routing and offline claim/collection dossier generation. No API key is needed for the current CLI.
- Added optional OCR, text/code ingestion, and opt-in Python/R script checks.
- Made row-level topic-and-number matching more conservative so an unrelated number in a table does not by itself verify a claim.
- Expanded citation validation to check excerpts and applicable page, row, and sheet bounds; added collection citation validation and Markdown rendering.
- Made Python script execution use the active interpreter, which avoids the Windows `python3` Store alias. Missing `Rscript` is reported instead of attempting to run an R script with Python.
- Added focused unit tests for the above workflows.

## Limitations

- The offline claim extractor is cue-based and can select title/header text or miss important claims. It only returns up to five candidate claims.
- A row-level keyword and numeric match is a screening heuristic, not proof of statistical validity or causal support. The tool does not reproduce an entire analysis or independently assess methods.
- `Contradicted` is part of the dossier schema but is not currently produced by the offline reviewer.
- Row-level claim matching uses at most 200 rows per table/sheet. Ingestion retains at most 500 CSV rows and 250 rows per Excel sheet; files may contain additional data.
- Only the named manuscript PDF, supplement PDFs under `supplements/`, the listed table/text formats, and `.rda` files receive specialized processing. Scanned PDF OCR is optional and depends on external OCR tools.
- Collection-wide shared-cohort and conflict findings are simple heuristics and require manual confirmation.#