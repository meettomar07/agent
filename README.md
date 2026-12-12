# Testkart Exam News Agent

A Python agent for Vercel or local use that monitors official Indian exam portals, extracts evidence-backed facts, creates article drafts, and provides a dashboard for manual review and approval.

It covers recruitment, admit cards and city slips, results, answer keys, cut-offs, schedules, syllabus and eligibility exams. The default deterministic workflow needs no API key. Publishing is mock-only and email delivery is disabled.

## Quick start

Python 3.11 or later is required. Run from the repository root on Windows:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
Copy-Item .env.example .env
.venv\Scripts\python.exe -m testkart_intelligence.cli init
.venv\Scripts\python.exe -m testkart_intelligence.cli doctor
.venv\Scripts\python.exe -m testkart_intelligence.cli serve --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/. On Linux or macOS, use `python3 -m venv .venv` and `.venv/bin/python` in place of the Windows interpreter path.

A fresh installation starts with an empty catalog. Local runtime files are excluded from Git. On Vercel, connect a shared Turso database as described in the deployment notes. If updating an existing installation, back up your `data/` folder before pulling this cleanup, then keep using your existing database through the paths in `.env`.

## Daily use

Click **Scan All Recruitment Sites** in the dashboard to check every enabled, verified official site for recruitment notices. Keep the page open to see progress and per-site errors, then select **View Recruitment Notices**. Document extraction and article review happen when you inspect a discovered notice.

```powershell
.venv\Scripts\python.exe -m testkart_intelligence.cli scan --source SSC
.venv\Scripts\python.exe -m testkart_intelligence.cli triage
```

Open a notice in the dashboard, inspect its official document, and review the extracted facts. Use **Generate Draft**, edit the article, and approve its current version manually. New draft versions invalidate previous approvals. Missing details, weak OCR and complex PDF tables need editorial checking.

For recurring scans, run `python -m testkart_intelligence.cli scheduler` in a dedicated terminal. Set `TESTKART_SCAN_HOURS` in `.env`. Background scheduling on dashboard startup is disabled by default.

To enable registered verified portals for the exam-news scope:

```powershell
.venv\Scripts\python.exe -m testkart_intelligence.cli sources enable-all-india
```

## Repository structure

| Path | Purpose |
| --- | --- |
| `testkart_intelligence/` | Application code: discovery, extraction, verification, writing, review, scheduling and mock publishing |
| `api/` | Existing Vercel entry point |
| `tests/` | Regression and acceptance tests |
| `tests/fixtures/` | Archived document snapshots, dataset manifests and ground-truth annotations |
| `tests/support/` | Pure test helpers |
| `docs/` | Review workflow and deployment notes |
| `examples/exam_news/` | Three unapproved article previews with source references |
| `data/` | Ignored local runtime storage |
| `pyproject.toml` | Dependencies, package discovery, resource files and pytest settings |
| `.env.example` | Configuration reference |

Historical reports, generated evaluations and one-off debugging scripts have been removed from the current tree. Previous versions remain in Git history. Benchmark fixtures remain because the extraction regressions depend on them.

## Configuration and OCR

Copy `.env.example` to `.env` and edit only the settings you need. `TESTKART_RECRUITMENT_ONLY_MODE=False` includes all supported exam-news types. Optional Gemini suggestions require an API key, source evidence and manual confirmation.

Vercel installs the cloud extra with portable English OCR. Low-confidence and unsupported-script documents still need review.

For local Tesseract OCR, install the Tesseract application on PATH and run:

```powershell
.venv\Scripts\python.exe -m pip install -e ".[ocr]"
```

Unreadable documents are flagged for review. OCR and long PDFs require checking against the original. Windows execution and Windows-specific OCR still need local verification.

## Testing

```powershell
.venv\Scripts\python.exe -m pytest -q
```

Tests use disposable databases and mocked external HTTP. Fixture metadata is under `tests/fixtures/manifests/`; importing test helpers performs no document extraction or report generation. The archived PDFs are retained for reproducible accuracy and layout checks and are excluded from Vercel deployment.

See the [exam-news workflow](docs/exam-news.md), [article previews](examples/exam_news/README.md), [fixture notes](tests/fixtures/README.md), and [deployment notes](docs/deployment.md).
