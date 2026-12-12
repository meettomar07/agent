# Archived exam-news extraction previews

These unapproved machine drafts were generated from official-source PDF snapshots already in this repository, using the deterministic writer and local Tesseract OCR where needed. They are examples for editorial review, not current news, human-approved articles, or proof of current official deadlines. The PDFs were not re-downloaded for this run.

| Preview | Source snapshot | Automated QA | Editorial work still required |
| --- | --- | --- | --- |
| [Recruitment](recruitment.md) | TNPSC Notification 11/2024, Diploma/ITI CTSE | Blocked by source-table layout rule | Reconstruct complex age tables, check post-wise coverage and remove repeated extracted prose |
| [Admit card](admit_card.md) | NTA UGC-NET re-examination notice, 4 September 2026 | Passed automated checks | Check OCR, particularly portal spelling and contact details, against the original page |
| [Schedule](schedule.md) | NTA NITTT notice, 23 July 2026 | Passed automated checks | Check OCR, exam-mode wording, timings and candidate instructions against both original pages |

An automated pass does not count as human approval. The output preserves source material to support the editor. It does not guarantee that every section of a long PDF was extracted or that OCR retained every character correctly. Only verified, sufficiently confident parent links can supply background, and each draft pins the source versions used.

## Source identity

Snapshots are under `tests/fixtures/documents/development_notices/`.

| Snapshot | Official source | SHA-256 |
| --- | --- | --- |
| `dev_08_tnpsc_ctse_diploma_recruitment.pdf` | https://www.tnpsc.gov.in/Document/english/CTSE_DIP_Eng_13.08.2024_.pdf | `12e3c4f72c4c2fc56688998ab9dcc88aabea208c1990eebc1005b3df6fa1e5a5` |
| `dev_04_nta_ugc_net_reexam_admit_card.pdf` | https://nta.ac.in/Download/Notice/Notice_20260904214736.pdf | `879befde17ef627aae4cfc2bd4fa29847768d6ca1d39c83f62d71f418807c4f6` |
| `dev_05_nta_nittt_exam_schedule.pdf` | https://nta.ac.in/Download/Notice/Notice_20260723191910.pdf | `c5b37f70e31c04288d6d3619b9d73fb0a2378c0ae9b40860e82d3eb1e8f9948d` |
