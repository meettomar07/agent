"""Retain source paragraphs and tables for detailed exam-news articles."""

import re
from typing import Any, Dict, List

from testkart_intelligence.extraction.fact_extractor import ExtractedFactItem


SECTION_LABELS = {
    "vacancies": "Vacancy Details",
    "eligibility": "Eligibility Criteria",
    "age": "Age Limit and Relaxations",
    "fees": "Application Fee and Exemptions",
    "selection": "Selection Process",
    "pattern": "Exam Pattern",
    "syllabus": "Syllabus",
    "salary": "Salary and Pay Scale",
    "documents": "Documents Required",
    "instructions": "How to Apply or Access the Update",
    "schedule": "Detailed Schedule",
    "update": "What Has Changed",
    "cutoffs": "Cut-off Marks",
}

HEADINGS = {
    "vacancies": r"(?:post[- ]wise\s+|category[- ]wise\s+)?vacanc(?:y|ies)(?:\s+details|\s+position)?",
    "eligibility": r"(?:educational|essential|minimum educational)\s+qualifications?|eligibility(?:\s+criteria)?",
    "age": r"age\s+(?:limits?(?:\s+and\s+relaxations?)?|relaxations?|concessions?)",
    "fees": r"(?:application|examination)\s+fee(?:s|\s+and\s+exemptions)?|fee\s+(?:details|exemptions)",
    "selection": r"(?:selection|recruitment)\s+(?:process|procedure|stages)|mode\s+of\s+selection",
    "pattern": r"(?:exam(?:ination)?\s+pattern|scheme\s+of\s+(?:exam(?:ination)?|selection))",
    "syllabus": r"(?:detailed\s+)?syllabus",
    "salary": r"(?:salary|pay\s+(?:scale|level|matrix)|remuneration)",
    "documents": r"(?:documents|certificates)\s+(?:required|to\s+be\s+uploaded)",
    "instructions": r"how\s+to\s+(?:apply|download|check)|(?:application|download)\s+(?:procedure|instructions)|procedure\s+for\s+(?:applying|downloading)|instructions\s+to\s+candidates",
    "schedule": r"(?:important|revised)\s+dates|(?:revised\s+)?(?:exam(?:ination)?|application)\s+schedule",
    "update": r"(?:revised\s+schedule|revised\s+notification|changes\s+in\s+schedule)",
    "cutoffs": r"(?:category[- ]wise\s+)?cut[- ]?off(?:\s+marks)?",
}


def _heading(line: str):
    cleaned = re.sub(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s+)", "", line).strip()
    for key, pattern in HEADINGS.items():
        match = re.fullmatch(rf"(?:{pattern})\s*[:\-–]?\s*", cleaned, re.I)
        if match:
            return key
    return None


def extract_article_sections(pages: List[Dict[str, Any]], doc_hash=None, source_url=None, notice_title=""):
    """Copy supported source material, retaining one evidence record per page/block.

    No missing qualification, fee, stage, syllabus or salary detail is inferred.
    Large sections remain in the original document for editorial review.
    """
    facts = []
    seen = set()
    tables = pages[0].get("document_tables", []) if pages else []
    for page in pages:
        page_number = page["page_number"]
        text = page.get("text", "")
        normalized_text = " ".join(text.split())

        def retain(key, value, evidence, method):
            identity = (key, re.sub(r"[^\w]+", " ", value).strip().lower())
            if identity in seen or not value.strip():
                return
            seen.add(identity)
            facts.append(ExtractedFactItem(
                key=f"content_{key}", value=value.strip(), evidence_text=evidence,
                page_number=page_number, confidence=1.0, status="VERIFIED",
                notes="Source paragraphs and cells retained for editorial review",
                extraction_method=method, document_hash=doc_hash, source_url=source_url,
            ))

        cells_by_section = {}
        for table in tables:
            if table.get("page_number", 1) != page_number:
                continue
            rows = [[" ".join(str(cell or "").split()) for cell in row] for row in table.get("rows", [])]
            table_header = [" ".join(str(cell or "").split()) for cell in table.get("header", [])]
            if table_header and rows and rows[0] != table_header:
                rows.insert(0, table_header)
            if len(rows) < 2:
                continue
            header = " ".join(table.get("header", []) or rows[0]).lower()
            key = None
            for candidate, pattern in (
                ("vacancies", r"vacanc"), ("cutoffs", r"cut[- ]?off"), ("pattern", r"marks|questions|duration"),
                ("eligibility", r"qualif|eligib"), ("syllabus", r"syllabus|major subjects|topics"),
                ("age", r"\bage\b|relaxation"), ("fees", r"\bfee|amount"),
                ("salary", r"pay\s+(?:level|scale)|salary"),
                ("schedule", r"\bdate|schedule"),
            ):
                if re.search(pattern, header):
                    key = candidate
                    break
            cells = [cell for row in rows for cell in row if cell]
            if key is None or not cells:
                continue
            width = max(len(row) for row in rows)
            fragmented_table = width > 12 or (width > 6 and sum(not cell for cell in rows[0]) / width > 0.4)
            if fragmented_table or not all(cell in normalized_text for cell in cells):
                facts.append(ExtractedFactItem(
                    key="article_section_review", value=f"{SECTION_LABELS[key]} table on page {page_number} needs reconstruction",
                    evidence_text=max(cells, key=len), page_number=page_number, confidence=0.0,
                    status="UNVERIFIED", notes="Table layout or cell evidence could not be safely retained. Reconstruct from the original and confirm after review.",
                    extraction_method="DOCUMENT_TABLE", document_hash=doc_hash, source_url=source_url,
                ))
                continue
            escaped_rows = [[cell.replace("|", "\\|") for cell in row] for row in rows]
            rendered = ["| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in escaped_rows]
            rendered.insert(1, "| " + " | ".join(["---"] * width) + " |")
            evidence = max(cells, key=len)
            table_text = "\n".join(rendered)
            if len(table_text) <= 12000:
                cells_by_section.setdefault(key, []).extend(cells)
                retain(key, table_text, evidence, "DOCUMENT_TABLE")

        lines = text.splitlines(keepends=True)
        start = None
        active_key = None
        for index, line in enumerate(lines + [""]):
            key = _heading(line)
            boundary = key is not None or index == len(lines)
            if not boundary:
                # A new numbered/uppercase heading also ends the previous section.
                stripped = line.strip()
                boundary = bool(active_key and len(stripped) < 100 and (
                    re.match(r"^\d+(?:\.\d+)*[.)]\s+[A-Z][A-Z /\-]{3,}$", stripped)
                    or (len(stripped) > 5 and stripped.isupper() and not re.search(r"\d", stripped))
                ))
            if boundary:
                if active_key and start is not None:
                    body = "".join(lines[start + 1:index]).strip()
                    evidence = body
                    if active_key in cells_by_section:
                        # Keep explanatory prose without repeating cells rendered in a table.
                        body = "\n".join(
                            line.strip() for line in body.splitlines()
                            if len(line.strip()) >= 60
                            and not any(" ".join(line.split()) in cell for cell in cells_by_section[active_key])
                        )
                    body_lines = [line.strip() for line in body.splitlines() if line.strip()]
                    fragmented = len(body_lines) >= 8 and sum(len(line) < 25 for line in body_lines) / len(body_lines) > 0.45
                    if 60 <= len(body) <= 6000 and not fragmented:
                        retain(active_key, body, evidence, "DOCUMENT_SECTION")
                active_key = key
                start = index if key else None

        # Exact label/value statements supplement overview and independently named dates.
        scalar_labels = {
            "selection_process": r"selection\s+(?:process|procedure)",
            "application_mode": r"application\s+mode|mode\s+of\s+application",
            "exam_name": r"examination\s+name|name\s+of\s+(?:the\s+)?examination",
            "exam_mode": r"examination\s+mode|mode\s+of\s+examination",
            "exam_duration": r"examination\s+duration|duration\s+of\s+(?:the\s+)?examination",
            "city_intimation_date": r"exam\s+city\s+(?:slip\s+)?release\s+date|city\s+intimation\s+(?:slip\s+)?release\s+date",
            "registration_end_date": r"last\s+date\s+for\s+(?:online\s+)?registration",
            "application_submission_deadline": r"last\s+date\s+to\s+submit\s+(?:the\s+)?application\s+form|last\s+date\s+of\s+application\s+finalisation",
        }
        for line in text.splitlines():
            for key, label in scalar_labels.items():
                match = re.fullmatch(rf"\s*(?:{label})\s*[:：]\s*(\S.+)\s*", line, re.I)
                if match:
                    facts.append(ExtractedFactItem(
                        key=key, value=match.group(1).strip(), evidence_text=line.strip(),
                        page_number=page_number, confidence=1.0, status="VERIFIED",
                        notes="Explicit label and value in official document",
                        extraction_method="DOCUMENT_SECTION", document_hash=doc_hash, source_url=source_url,
                    ))
        if re.search(r"admit\s+card|city\s+intimation|hall\s+ticket|revis|reschedul|schedule|time\s*table|answer\s+key|\bresult\b|cut[- ]?off", notice_title, re.I):
            body_start = re.search(
                r"(?im)^\s*(?:(?:[0-9]+|[IVXLCDM]+)[.)]\s*)?(?:the\b|candidates\b|applicants\b|it\s+is\b|this\s+is\b|with\s+reference\b|in\s+(?:continuation|pursuance)\b)",
                text,
            )
            if body_start:
                body = text[body_start.start():]
                footer = re.search(r"(?im)^.{0,30}(?:senior\s+director|director\s*\(|website\s*:|telephone\s*:|helpline\s+number\s*:)", body)
                if footer:
                    body = body[:footer.start()]
                if 60 <= len(body.strip()) <= 5000:
                    retain("update", body.strip(), body.strip(), "DOCUMENT_SECTION")
    return facts
