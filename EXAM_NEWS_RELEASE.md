# Exam-news local release

This update adds source-backed detail to the local Testkart editorial workflow. It covers recruitment, admit cards and city slips, results, answer keys, cut-offs, schedules, syllabus, cancellations and eligibility examinations.

## Update an existing installation

After checking out this release branch, run these commands in the repository folder:

```powershell
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\python.exe -m testkart_intelligence.cli init
.venv\Scripts\python.exe -m testkart_intelligence.cli triage
```

Set `TESTKART_RECRUITMENT_ONLY_MODE=False` in `.env`. To enable the registered verified sources for this scope, run:

```powershell
.venv\Scripts\python.exe -m testkart_intelligence.cli sources enable-all-india
.venv\Scripts\python.exe -m testkart_intelligence.cli doctor
.venv\Scripts\python.exe -m testkart_intelligence.cli serve --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/ and select Notices. The default latest-news view requires a recent publication date or an open recruitment deadline. All retains the rest of the catalog. The GitHub code update does not run triage on your computer or update your local database.

## Review a notice

1. Inspect the official document. Use **Ingest & Extract Facts** to process or refresh it. Re-ingesting the same document adds newly supported source sections without duplicating its version or overwriting corrections.
2. Check the extracted values and page evidence. Correct or confirm facts only after reading the original. Complex table layouts and weak OCR need manual review.
3. Use **Generate Draft** or **Generate New Draft Version**. This creates a fresh article version with its own source-version references and QA results.
4. Edit the article for completeness and readability, check the latest official updates, and approve the current version manually. Changes invalidate earlier approvals.

## What changed in the catalog

A disposable copy of the shipped 260-row database retained all 260 rows after triage. WBPSC classifications changed from 24 recruitment notices and 3 results to 12 recruitment notices, 8 results, 5 schedules and 2 application-window updates. Four identical-title groups were proposed for review. Distinct updates sharing an advertisement number stay separate.

These are results from the repository snapshot, not a claim that the live Testkart database has been changed. Historical and undated records are retained for research.

## Output and limits

[Three archived extraction previews](examples/exam_news/README.md) show the actual generated output and its remaining editorial work. The TNPSC recruitment example fails automatic approval because complex tables need reconstruction. The NTA examples pass automated checks but still need OCR and editorial verification. These previews are not current news.

The writer preserves supported paragraphs, tables and source-page references. It does not guarantee complete extraction of a long PDF or supply missing details from memory. A confidently linked original notice can supply verified background, with dates kept specific to the current update.

The default deterministic workflow needs no API key. Optional Gemini suggestions require source evidence and manual confirmation. Optional Tesseract OCR requires the Tesseract application on PATH and `pip install -e ".[ocr]"`.

Validation is performed on Linux with Python 3.12. Windows execution and Windows-specific OCR still require a local check. Publishing remains mock-only, and email dispatch remains disabled.
