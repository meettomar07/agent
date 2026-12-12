"""Verification Agent and Document Ingestion Pipeline."""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import sqlite3
from dateutil import parser as date_parser

from testkart_intelligence.config import settings
from testkart_intelligence.database.connection import get_db
from testkart_intelligence.discovery.fetcher import SafeFetcher
from testkart_intelligence.extraction.pdf_extractor import PdfDocumentExtractor, PdfExtractionError
from testkart_intelligence.extraction.html_extractor import HtmlDocumentExtractor
from testkart_intelligence.extraction.fact_extractor import FactExtractor, ExtractedFactItem


class VerificationAgent:
    """Verifies extracted facts against original official evidence and stores immutable versions."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path
        self.pdf_extractor = PdfDocumentExtractor()
        self.html_extractor = HtmlDocumentExtractor()

    def process_and_verify_document(
        self,
        notice_id: str,
        doc_bytes: bytes,
        doc_url: str,
        content_type: str,
    ) -> Tuple[str, List[ExtractedFactItem]]:
        """Ingest document, extract text, verify facts against evidence, and store version.

        Returns:
            Tuple of (version_id, verified_facts_list)
        """
        doc_hash = SafeFetcher.compute_sha256(doc_bytes)
        now_iso = datetime.now(timezone.utc).isoformat()

        # Determine document type (PDF vs HTML)
        is_pdf = doc_url.lower().endswith(".pdf") or "application/pdf" in content_type.lower() or doc_bytes[:4] == b"%PDF"
        doc_type = "PDF" if is_pdf else "HTML"
        ext = "pdf" if is_pdf else "html"

        # 1. Save document to immutable storage path
        settings.DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
        storage_path = settings.DOCUMENTS_DIR / f"{doc_hash}.{ext}"
        if not storage_path.exists():
            with open(storage_path, "wb") as f:
                f.write(doc_bytes)

        # 2. Extract text and page structure
        is_corrupt_doc = False
        is_encrypted_doc = False
        if is_pdf:
            try:
                full_text, pages, page_count = self.pdf_extractor.extract(doc_bytes)
            except PdfExtractionError as exc:
                if exc.code == "ENCRYPTED_PDF":
                    is_encrypted_doc = True
                    full_text = f"[DOCUMENT ENCRYPTED: {exc.message}]"
                else:
                    is_corrupt_doc = True
                    full_text = f"[DOCUMENT EXTRACTION FAILED: {exc.message}]"
                pages = [{"page_number": 1, "text": full_text, "tables": [], "is_scanned": True, "ocr_confidence": 0.0}]
                page_count = 1
            except Exception as exc:
                is_corrupt_doc = True
                full_text = f"[DOCUMENT EXTRACTION FAILED: {exc}]"
                pages = [{"page_number": 1, "text": full_text, "tables": [], "is_scanned": True, "ocr_confidence": 0.0}]
                page_count = 1
        else:
            html_text = doc_bytes.decode("utf-8", errors="replace")
            full_text, pages, page_count = self.html_extractor.extract(html_text)

        with get_db(self.db_path) as conn:
            # Serialize version allocation so retries and concurrent ingestions reuse
            # the same immutable document version and preserve editorial corrections.
            conn.execute("BEGIN IMMEDIATE")
            if self.db_path is None and settings.DATABASE_URL:
                from testkart_intelligence.database.documents import archive_document
                archive_document(conn, doc_bytes, "PDF" if is_pdf else "HTML")
            existing = conn.execute(
                "SELECT id FROM notice_versions WHERE notice_id = ? AND document_hash = ?",
                (notice_id, doc_hash),
            ).fetchone()
            if existing:
                # Upgrade older ingestions with newly supported source sections only.
                # Existing scalar corrections and reviewer decisions remain authoritative.
                from testkart_intelligence.extraction.article_sections import extract_article_sections
                metadata = conn.execute("SELECT title, status FROM canonical_notices WHERE id = ?", (notice_id,)).fetchone()
                stored = conn.execute("SELECT fact_key, fact_value, page_number FROM extracted_facts WHERE notice_version_id = ?", (existing["id"],)).fetchall()
                identities = {(f["fact_key"], f["fact_value"], f["page_number"]) for f in stored}
                known_keys = {f["fact_key"] for f in stored}
                sections = extract_article_sections(pages, doc_hash=doc_hash, source_url=doc_url,
                                                    notice_title=metadata["title"] if metadata else "")
                scanned = [p for p in pages if p.get('is_scanned')]
                ocr_ready = scanned and all(p.get('ocr_confidence', 0) >= 0.60 for p in scanned)
                recovered = bool(metadata and metadata['status'] == 'SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW'
                                 and not is_corrupt_doc and not is_encrypted_doc
                                 and not any(p.get('has_legacy_font') for p in pages)
                                 and (ocr_ready or (not scanned and len(full_text.strip()) >= 50)))
                if recovered:
                    authority = conn.execute('SELECT authority_name FROM canonical_notices WHERE id = ?', (notice_id,)).fetchone()[0]
                    sections = FactExtractor.extract_from_pages(pages, authority, metadata['title'], doc_url, doc_hash)
                    conn.execute("UPDATE extracted_facts SET verified_status = 'SUPERSEDED', verification_notes = 'Source reprocessed successfully with OCR' WHERE notice_version_id = ? AND fact_key = 'document_readability' AND is_confirmed = 0 AND corrected_value IS NULL", (existing['id'],))
                    conn.execute('UPDATE notice_versions SET raw_text = ?, page_count = ? WHERE id = ?', (full_text, page_count, existing['id']))
                    conn.execute("UPDATE canonical_notices SET status = 'SCANNED_OCR_PROCESSED' WHERE id = ?", (notice_id,))
                if not recovered and (not metadata or 'BLOCKED' in metadata['status'] or 'FLAGGED' in metadata['status'] or metadata['status'] == 'HUMAN_REVIEW_REQUIRED'):
                    sections = []
                additions = [f for f in sections
                             if (f.key, f.value, f.page_number) not in identities
                             and (f.key.startswith("content_") or f.key not in known_keys)]
                for fact in self._verify_and_cross_check_facts(additions, full_text):
                    conn.execute("""INSERT INTO extracted_facts
                        (id, notice_version_id, fact_key, fact_value, normalized_value, extraction_method,
                         confidence, evidence_text, page_number, verified_status, verification_notes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (f"fct_{uuid.uuid4().hex[:12]}", existing["id"], fact.key, fact.value,
                         fact.normalized_value, fact.extraction_method, fact.confidence,
                         fact.evidence_text, fact.page_number, fact.status, fact.notes,
                         datetime.now(timezone.utc).isoformat()))
                if recovered:
                    from testkart_intelligence.classification.classifier import NoticeClassifier
                    NoticeClassifier.classify_and_update(notice_id, conn)
                stored_facts = conn.execute(
                    "SELECT * FROM extracted_facts WHERE notice_version_id = ? ORDER BY rowid",
                    (existing["id"],),
                ).fetchall()
                return existing["id"], [
                    ExtractedFactItem(
                        key=fact["fact_key"],
                        value=fact["corrected_value"] or fact["fact_value"],
                        normalized_value=None if fact["corrected_value"] else fact["normalized_value"],
                        evidence_text=fact["evidence_text"],
                        page_number=fact["page_number"],
                        confidence=fact["confidence"],
                        status=fact["verified_status"],
                        notes=fact["verification_notes"],
                        extraction_method=fact["extraction_method"],
                        document_hash=doc_hash,
                        source_url=doc_url,
                    )
                    for fact in stored_facts
                ]

            # Fetch canonical notice metadata
            notice_row = conn.execute(
                "SELECT id, source_id, authority_name, title, category, state FROM canonical_notices WHERE id = ?",
                (notice_id,),
            ).fetchone()
            if not notice_row:
                raise ValueError(f"Canonical notice {notice_id} not found")

            # Determine next version number
            last_v = conn.execute(
                "SELECT max(version_number) as max_v FROM notice_versions WHERE notice_id = ?",
                (notice_id,),
            ).fetchone()
            next_version = (last_v["max_v"] or 0) + 1

            version_id = f"ver_{uuid.uuid4().hex[:12]}"

            # 3. Insert immutable notice_version record
            conn.execute(
                """
                INSERT INTO notice_versions (
                    id, notice_id, version_number, document_url, document_hash,
                    document_type, storage_path, raw_text, page_count, retrieved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_id,
                    notice_id,
                    next_version,
                    doc_url,
                    doc_hash,
                    doc_type,
                    str(storage_path),
                    full_text,
                    page_count,
                    now_iso,
                ),
            )

            # 4. Determine canonical status based on document readability and OCR
            has_digital_text = any(
                len(p.get("text", "").strip()) >= 50 and not p.get("is_scanned")
                for p in pages
            )
            all_pages_scanned = all(p.get("is_scanned") for p in pages) or "[SCANNED DOCUMENT" in full_text
            has_legacy_font = "[LEGACY_NON_UNICODE_FONT_DETECTED" in full_text or any(p.get("has_legacy_font") for p in pages)

            ocr_confidences = [p.get("ocr_confidence", 0.0) for p in pages if p.get("is_scanned")]
            avg_ocr_confidence = (sum(ocr_confidences) / len(ocr_confidences)) if ocr_confidences else 0.0
            has_valid_ocr_text = any(
                len(p.get("text", "").strip()) >= 50
                and not p.get("text", "").startswith("[SCANNED DOCUMENT")
                for p in pages
                if p.get("is_scanned")
            )
            ocr_meets_threshold = (avg_ocr_confidence >= 0.60) and has_valid_ocr_text

            if is_encrypted_doc:
                canonical_status = "ENCRYPTED_PDF_FLAGGED_FOR_HUMAN_REVIEW"
            elif is_corrupt_doc:
                canonical_status = "SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW"
            elif has_legacy_font:
                canonical_status = "NON_UNICODE_ENCODING_FLAGGED_FOR_HUMAN_REVIEW"
            elif all_pages_scanned and not ocr_meets_threshold:
                canonical_status = "SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW"
            elif all_pages_scanned and ocr_meets_threshold:
                canonical_status = "SCANNED_OCR_PROCESSED"
            elif has_digital_text:
                canonical_status = "EXTRACTED"
            else:
                canonical_status = "SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW"

            # 5. Extract structured facts (or route to human review if scanned/unreadable)
            if is_encrypted_doc:
                extracted_facts = [
                    ExtractedFactItem(
                        key="document_readability",
                        value="ENCRYPTED_DOCUMENT",
                        evidence_text=full_text,
                        page_number=1,
                        confidence=0.0,
                        status="ENCRYPTED_PDF_FLAGGED_FOR_HUMAN_REVIEW",
                        notes="Document is encrypted or password-protected; flagged for human review",
                        extraction_method="PDF_TEXT",
                        document_hash=doc_hash,
                        source_url=doc_url,
                    )
                ]
            elif is_corrupt_doc:
                extracted_facts = [
                    ExtractedFactItem(
                        key="document_readability",
                        value="DOCUMENT_CORRUPT_OR_UNREADABLE",
                        evidence_text=full_text,
                        page_number=1,
                        confidence=0.0,
                        status="SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW",
                        notes="Document payload is corrupt or unreadable; flagged for human verification",
                        extraction_method="PDF_TEXT",
                        document_hash=doc_hash,
                        source_url=doc_url,
                    )
                ]
            elif canonical_status == "SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW":
                extracted_facts = [
                    ExtractedFactItem(
                        key="document_readability",
                        value="SCANNED_DOCUMENT_OCR_UNAVAILABLE",
                        evidence_text="Page text density < 50 characters; OCR unconfigured or low confidence",
                        page_number=1,
                        confidence=0.0,
                        status="SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW",
                        notes="Document is scanned image; automated OCR unavailable or low confidence; flagged for human verification",
                        extraction_method="OCR",
                        document_hash=doc_hash,
                        source_url=doc_url,
                    )
                ]
            else:
                extracted_facts = FactExtractor.extract_from_pages(
                    pages=pages,
                    authority_name=notice_row["authority_name"],
                    notice_title=notice_row["title"],
                    official_url=doc_url,
                    doc_hash=doc_hash,
                )
                if any(p.get("is_scanned") for p in pages) and ocr_meets_threshold:
                    extracted_facts.append(
                        ExtractedFactItem(
                            key="document_readability",
                            value="SCANNED_DOCUMENT_OCR_PROCESSED",
                            evidence_text=f"Local OCR extracted text across {page_count} page(s) (avg confidence: {avg_ocr_confidence:.2f})",
                            page_number=1,
                            confidence=round(avg_ocr_confidence, 2),
                            status="VERIFIED",
                            notes=f"Processed via local OCR with empirical confidence {avg_ocr_confidence:.2f}",
                            extraction_method="OCR",
                            document_hash=doc_hash,
                            source_url=doc_url,
                        )
                    )

            # 6. Run verification & contradiction checks on facts
            verified_facts = self._verify_and_cross_check_facts(extracted_facts, full_text)

            # 7. Insert verified facts into extracted_facts table (preserving full evidence and extraction method)
            for fact in verified_facts:
                fact_id = f"fct_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO extracted_facts (
                        id, notice_version_id, fact_key, fact_value, normalized_value, extraction_method,
                        confidence, evidence_text, page_number, verified_status, verification_notes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fact_id,
                        version_id,
                        fact.key,
                        fact.value,
                        getattr(fact, "normalized_value", None) or fact.value,
                        getattr(fact, "extraction_method", "PDF_TEXT"),
                        fact.confidence,
                        fact.evidence_text,
                        fact.page_number,
                        fact.status,
                        fact.notes,
                        now_iso,
                    ),
                )

            # 8. Corrigendum and Material Fact Change Detection across versions
            if next_version > 1:
                prev_v_num = next_version - 1
                prev_ver = conn.execute(
                    "SELECT id, document_hash FROM notice_versions WHERE notice_id = ? AND version_number = ?",
                    (notice_id, prev_v_num),
                ).fetchone()
                if prev_ver:
                    prev_facts = conn.execute(
                        "SELECT fact_key, fact_value, normalized_value FROM extracted_facts WHERE notice_version_id = ?",
                        (prev_ver["id"],),
                    ).fetchall()
                    prev_map = {row["fact_key"]: (row["normalized_value"] or row["fact_value"]) for row in prev_facts}

                    material_keys = {
                        "application_start_date",
                        "application_end_date",
                        "fee_payment_deadline",
                        "exam_date",
                        "total_vacancies",
                        "age_limit",
                        "eligibility_qualification",
                        "correction_window_start_date",
                        "correction_window_end_date",
                    }
                    changed_facts = []
                    for fact in verified_facts:
                        if fact.key in material_keys and fact.key in prev_map:
                            curr_val = getattr(fact, "normalized_value", None) or fact.value
                            prev_val = prev_map[fact.key]
                            if str(curr_val).strip() != str(prev_val).strip():
                                changed_facts.append({"key": fact.key, "old": prev_val, "new": curr_val})

                    if changed_facts:
                        # Material recruitment facts changed!
                        # Invalidate existing approved editorial records and reset draft articles
                        article_rows = conn.execute(
                            "SELECT id FROM blog_articles WHERE canonical_notice_id = ?", (notice_id,)
                        ).fetchall()
                        if article_rows:
                            article_ids = [r["id"] for r in article_rows]
                            placeholders = ",".join("?" * len(article_ids))
                            conn.execute(
                                f"""
                                UPDATE approval_records
                                SET status = 'INVALIDATED', decision_notes = ?
                                WHERE status = 'APPROVED'
                                  AND article_version_id IN (
                                      SELECT id FROM article_versions WHERE article_id IN ({placeholders})
                                  )
                                """,
                                [f"Corrigendum (Version {next_version}) changed material facts: {', '.join(f['key'] for f in changed_facts)}"] + article_ids,
                            )
                            conn.execute(
                                f"""
                                UPDATE blog_articles
                                SET status = 'DRAFT'
                                WHERE id IN ({placeholders})
                                  AND status IN ('QA_PASSED', 'PENDING_APPROVAL', 'APPROVED')
                                """,
                                article_ids,
                            )

                        canonical_status = "REVISION_DETECTED"
                        audit_id = f"aud_{uuid.uuid4().hex[:12]}"
                        conn.execute(
                            """
                            INSERT INTO audit_events (id, entity_type, entity_id, action, actor, payload_json, timestamp)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                audit_id,
                                "canonical_notices",
                                notice_id,
                                "CORRIGENDUM_MATERIAL_FACTS_CHANGED",
                                "verification_agent",
                                json.dumps({
                                    "notice_id": notice_id,
                                    "previous_version": prev_v_num,
                                    "current_version": next_version,
                                    "changed_facts": changed_facts,
                                }),
                                now_iso,
                            ),
                        )

            # Update canonical notice status
            conn.execute(
                "UPDATE canonical_notices SET status = ?, last_updated_at = ? WHERE id = ?",
                (canonical_status, now_iso, notice_id),
            )

            # Classify notice and link to parent recruitment notice if applicable
            from testkart_intelligence.classification.classifier import NoticeClassifier
            NoticeClassifier.classify_and_update(notice_id, conn)

        return version_id, verified_facts

    def _verify_and_cross_check_facts(
        self,
        facts: List[ExtractedFactItem],
        full_text: str,
    ) -> List[ExtractedFactItem]:
        """Verify each fact against original text, check logical consistency, and flag contradictions."""
        import re
        fact_map: Dict[str, ExtractedFactItem] = {f.key: f for f in facts}

        # Check 1: Existence of supporting quote in full document text (for document-extracted facts)
        for fact in facts:
            date_keys = {
                'publication_date', 'application_start_date', 'application_end_date', 'exam_date',
                'admit_card_date', 'result_date', 'fee_payment_deadline', 'city_intimation_date',
                'registration_end_date', 'application_submission_deadline',
                'correction_window_start_date', 'correction_window_end_date', 'age_reference_date',
            }
            if fact.key in date_keys and fact.status == 'VERIFIED' and not fact.normalized_value:
                if not re.search(r'to be announced|not yet announced|will be notified|awaited', fact.value, re.I):
                    fact.status = 'UNVERIFIED'
                    fact.notes = 'Date could not be normalized from the source value; editorial review required'
            if fact.key in ("recruiting_authority", "official_source_url"):
                # Registry facts are verified via official domain allowlist
                continue

            # Structured table facts extracted by TableExtractor from document table rows
            if fact.notes and "TableExtractor" in fact.notes:
                continue

            if fact.evidence_text and fact.status == "VERIFIED":
                # Check if evidence snippet exists in raw text
                snippet = fact.evidence_text.strip()
                cleaned_snippet = re.sub(r"^(?:Age Table|Qualification Table|Schedule Table|Table Row)[^:]*:\s*", "", snippet)
                if (
                    snippet not in full_text
                    and cleaned_snippet not in full_text
                    and fact.value not in full_text
                ):
                    fact.status = "UNVERIFIED"
                    fact.notes = "Supporting quote not found verbatim in official document text"

        # Check 2: Contradiction between start date and end date, and deadline integrity
        if "application_start_date" in fact_map and "application_end_date" in fact_map:
            start_f = fact_map["application_start_date"]
            end_f = fact_map["application_end_date"]
            try:
                dt_start = date_parser.parse(start_f.value, dayfirst=True)
                dt_end = date_parser.parse(end_f.value, dayfirst=True)
                if dt_end < dt_start:
                    end_f.status = "CONTRADICTORY"
                    end_f.notes = f"Application closing date ({end_f.value}) is before start date ({start_f.value})"
            except Exception:
                pass

        # Check 2b: Prevent age-limit cut-off dates from being confused with application schedule dates
        for d_key in ("application_start_date", "application_end_date"):
            if d_key in fact_map:
                d_f = fact_map[d_key]
                ev_lower = (d_f.evidence_text or "").lower()
                if any(cut in ev_lower for cut in ("as on", "crucial date", "cut-off date for age", "age reckoning", "age as on", "reckoned as on")) and not any(sub in ev_lower for sub in ("submission", "apply", "closing", "last date", "commencement")):
                    d_f.status = "CONTRADICTORY"
                    d_f.notes = f"Age cut-off date ({d_f.value}) mistaken for application schedule date"

        # Check 2c: Disambiguate examination dates from application deadlines
        if "application_end_date" in fact_map:
            end_f = fact_map["application_end_date"]
            ev_lower = (end_f.evidence_text or "").lower()
            is_exam_label = any(term in ev_lower for term in ("date of examination", "schedule of cbt", "examination date", "cbt date", "tier-1 exam", "tier-2 exam", "examination will be held on", "test to be held"))
            has_app_label = any(app_term in ev_lower for app_term in ("online submission", "apply", "receipt of application", "submission of online", "application form", "closing date", "last date"))
            if is_exam_label and not has_app_label:
                end_f.status = "CONTRADICTORY"
                end_f.notes = f"Examination date ({end_f.value}) mistaken for application closing deadline"

        if "exam_date" in fact_map:
            exam_f = fact_map["exam_date"]
            ev_lower = (exam_f.evidence_text or "").lower()
            is_app_label = any(term in ev_lower for term in ("submission of online application", "submission of application", "dates for submission", "opening date", "closing date", "online application window", "last date to apply"))
            has_exam_label = any(term in ev_lower for term in ("exam", "cbt", "test", "held on", "schedule of tier", "examination"))
            if is_app_label and not has_exam_label:
                exam_f.status = "CONTRADICTORY"
                exam_f.notes = f"Application submission date ({exam_f.value}) mistaken for exam date"

        # Check 2d: Disambiguate publication date vs application start date
        if "publication_date" in fact_map and "application_start_date" in fact_map:
            pub_f = fact_map["publication_date"]
            start_f = fact_map["application_start_date"]
            try:
                dt_pub = date_parser.parse(getattr(pub_f, "normalized_value", None) or pub_f.value, dayfirst=True)
                dt_start = date_parser.parse(getattr(start_f, "normalized_value", None) or start_f.value, dayfirst=True)
                if dt_pub > dt_start:
                    start_f.status = "CONTRADICTORY"
                    start_f.notes = f"Application start date ({start_f.value}) precedes notification publication date ({pub_f.value})"
            except Exception:
                pass
            ev_start = (start_f.evidence_text or "").lower()
            if (
                getattr(pub_f, "normalized_value", None) != getattr(start_f, "normalized_value", None)
                and any(term in ev_start for term in ("date of notification", "published on", "dated:", "advertisement dated"))
                and not any(term in ev_start for term in ("apply", "submission", "online", "commencement", "opening", "schedule"))
            ):
                start_f.status = "CONTRADICTORY"
                start_f.notes = f"Notification publication date ({start_f.value}) mistaken for application start date"

        # Check 2e: Disambiguate fee payment deadline vs application closing deadline
        if "fee_payment_deadline" in fact_map and "application_end_date" in fact_map:
            fee_f = fact_map["fee_payment_deadline"]
            end_f = fact_map["application_end_date"]
            try:
                dt_fee = date_parser.parse(getattr(fee_f, "normalized_value", None) or fee_f.value, dayfirst=True)
                dt_end = date_parser.parse(getattr(end_f, "normalized_value", None) or end_f.value, dayfirst=True)
                if dt_fee < dt_end:
                    fee_f.status = "CONTRADICTORY"
                    fee_f.notes = f"Fee payment deadline ({fee_f.value}) precedes application closing deadline ({end_f.value})"
            except Exception:
                pass
            ev_end = (end_f.evidence_text or "").lower()
            has_fee_phrase = any(term in ev_end for term in ("payment of fee", "payment of fees", "fee payment", "pay the fee", "fee submission", "offline challan"))
            has_app_phrase = any(term in ev_end for term in ("application", "apply", "submission", "submit", "closing date", "last date for receipt"))
            if has_fee_phrase and not has_app_phrase:
                end_f.status = "CONTRADICTORY"
                end_f.notes = f"Fee payment deadline ({end_f.value}) mistaken for application closing date"

        # Check 2f: Disambiguate examination date vs admit card release date
        if "exam_date" in fact_map and "admit_card_date" in fact_map:
            exam_f = fact_map["exam_date"]
            admit_f = fact_map["admit_card_date"]
            try:
                dt_exam = date_parser.parse(getattr(exam_f, "normalized_value", None) or exam_f.value, dayfirst=True)
                dt_admit = date_parser.parse(getattr(admit_f, "normalized_value", None) or admit_f.value, dayfirst=True)
                if dt_admit > dt_exam:
                    admit_f.status = "CONTRADICTORY"
                    admit_f.notes = f"Admit card release date ({admit_f.value}) is after examination date ({exam_f.value})"
            except Exception:
                pass

        # Check 2g: Validate correction window timeline
        if "correction_window_start_date" in fact_map and "correction_window_end_date" in fact_map:
            cw_start = fact_map["correction_window_start_date"]
            cw_end = fact_map["correction_window_end_date"]
            try:
                dt_cws = date_parser.parse(getattr(cw_start, "normalized_value", None) or cw_start.value, dayfirst=True)
                dt_cwe = date_parser.parse(getattr(cw_end, "normalized_value", None) or cw_end.value, dayfirst=True)
                if dt_cwe < dt_cws:
                    cw_end.status = "CONTRADICTORY"
                    cw_end.notes = f"Correction window end date ({cw_end.value}) precedes correction window start date ({cw_start.value})"
            except Exception:
                pass

        # Check 3: Vacancy value must be positive integer and not question/mark count or sub-post count
        if "total_vacancies" in fact_map:
            vac_f = fact_map["total_vacancies"]
            try:
                val = int(vac_f.value)
                if val <= 0:
                    vac_f.status = "CONTRADICTORY"
                    vac_f.notes = f"Invalid non-positive vacancy count: {val}"
                else:
                    ev = (vac_f.evidence_text or "").lower()
                    if any(k in ev for k in ("question", "mark", "shift", "item", "section")):
                        vac_f.status = "CONTRADICTORY"
                        vac_f.notes = f"Extracted number {val} refers to questions/examination structure, not vacancies"
                    elif any(p_term in ev for p_term in ("assistant", "deputy", "director", "officer", "lecturer", "professor")) and not any(tot in ev for tot in ("total", "grand total", "aggregate")):
                        if re.search(r"distribution of vacancies|breakup of vacancies|tabular breakdown|breakdown", full_text, re.IGNORECASE):
                            vac_f.status = "POST_WISE_BREAKDOWN_FLAGGED_FOR_REVIEW"
                            vac_f.notes = f"Extracted value {vac_f.value} appears to be a post-specific vacancy count rather than aggregate total"
            except ValueError:
                vac_f.status = "UNVERIFIED"
                vac_f.notes = f"Vacancy value is not a valid integer: {vac_f.value}"

        # Check 4: Notice number sanity (must contain at least one digit, not plain dictionary words)
        if "notice_number" in fact_map:
            nn_f = fact_map["notice_number"]
            val = nn_f.value.strip()
            if not re.search(r"\d", val) or val.lower() in ("will", "dated", "notice", "advertisement"):
                nn_f.status = "UNVERIFIED"
                nn_f.notes = f"Notice identifier '{val}' contains no digits or is a common word"

        # Check 5: Fee sanity (must contain currency indicator and distinguish universal from category fees)
        if "application_fee" in fact_map:
            fee_f = fact_map["application_fee"]
            val = fee_f.value.strip()
            if val.lower().startswith("after completing") or len(val) > 100 or not any(sym in val for sym in ("₹", "Rs", "INR", "Nil", "Exempted")):
                fee_f.status = "UNVERIFIED"
                fee_f.notes = f"Application fee value '{val[:40]}' is malformed or contains procedural heading text"
            else:
                val_lower = val.lower()
                ev_lower = (fee_f.evidence_text or "").lower()
                concession_only = (
                    any(cat in val_lower or cat in ev_lower for cat in ("sc/st", "pwd", "handicapped", "women", "female", "reserved"))
                    and not any(gen in val_lower or gen in ev_lower for gen in ("general", "ur", "unreserved", "all other", "male", "others"))
                )
                if concession_only:
                    fee_f.status = "CATEGORY_FEE_FLAGGED_FOR_REVIEW"
                    fee_f.notes = f"Application fee '{val}' is category-specific (concession only); general/unreserved fee required"

        # Check 6: Age limit sanity (must not be an administrative instruction fragment)
        if "age_limit" in fact_map:
            age_f = fact_map["age_limit"]
            val = age_f.value.strip()
            if val.lower().startswith("candidates must have") or not re.search(r"\d{2}", val):
                age_f.status = "UNVERIFIED"
                age_f.notes = f"Age limit value '{val[:40]}' is malformed or contains procedural heading text"

        # Check 7: Eligibility Criteria Truncation check
        for q_key in ("eligibility", "eligibility_qualification"):
            if q_key in fact_map:
                qual_f = fact_map[q_key]
                q_val = qual_f.value.strip()
                truncated = False
                trunc_reason = ""
                if re.search(r"\b(?:or|and|from|with|possessing|in|of|to|for|viz\.?|etc\.?)\s*$", q_val, re.IGNORECASE):
                    truncated = True
                    trunc_reason = f"Ends with dangling conjunction/preposition '{q_val.split()[-1]}'"
                elif q_val.endswith(",") or q_val.endswith(":") or q_val.endswith(";"):
                    truncated = True
                    trunc_reason = "Ends with trailing punctuation delimiter"
                elif q_val.count("(") > q_val.count(")"):
                    truncated = True
                    trunc_reason = "Unclosed opening parenthesis"
                elif len(q_val) < 15 and not any(kw in q_val.lower() for kw in ("degree", "diploma", "10th", "12th", "graduate", "pg")):
                    truncated = True
                    trunc_reason = "String too short to represent complete qualification criteria"

                if truncated and qual_f.status == "VERIFIED":
                    qual_f.status = "TRUNCATED_ELIGIBILITY_FLAGGED_FOR_REVIEW"
                    qual_f.notes = f"Eligibility criteria text appears truncated across column/page boundaries ({trunc_reason}); flagged for review"

        return facts
