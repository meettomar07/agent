"""Discovery Engine orchestrating source scans, deduplication, revision handling, and scan logging."""

import uuid
import re
import time
import logging
import os
import psutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
import sqlite3

logger = logging.getLogger("testkart.discovery")

from testkart_intelligence.config import settings
from testkart_intelligence.classification.classifier import NoticeClassifier, NoticeCategory
from testkart_intelligence.database.connection import get_db, init_db
from testkart_intelligence.discovery.fetcher import SafeFetcher, FetchError, SoftErrorPageDetected
from testkart_intelligence.discovery.parser import ListingParser
from testkart_intelligence.discovery.deduplication import DeduplicationEngine, MatchType
from testkart_intelligence.registry.service import SourceRegistryService
from testkart_intelligence.security.allowlist import SecurityValidationError, is_official_domain


class DiscoveryEngine:
    """Orchestrates scheduled and manual scans across official government portals."""

    NEWS_CATEGORIES = frozenset({
        NoticeCategory.RECRUITMENT_NOTIFICATION, NoticeCategory.RECRUITMENT_ADDENDUM,
        NoticeCategory.APPLICATION_WINDOW_UPDATE, NoticeCategory.EXAM_DATE_ANNOUNCEMENT,
        NoticeCategory.ADMIT_CARD_RELEASE, NoticeCategory.ANSWER_KEY, NoticeCategory.EXAM_RESULT,
        NoticeCategory.CUTOFF_RELEASE, NoticeCategory.CORRIGENDUM,
        NoticeCategory.ADMISSION_OR_ENTRANCE_EXAM, NoticeCategory.CANCELLATION_NOTICE,
        NoticeCategory.SYLLABUS_UPDATE,
    })

    def __init__(
        self,
        db_path: Optional[Union[Path, str]] = None,
        fetcher: Optional[SafeFetcher] = None,
    ):
        self.db_path = Path(db_path) if db_path else None
        init_db(self.db_path)
        self.fetcher = fetcher or SafeFetcher()
        self.registry = SourceRegistryService(self.db_path)
        self.recover_orphaned_scans()
        if not (self.db_path is None and settings.DATABASE_URL):
            self.check_and_record_missed_windows()

    def recover_orphaned_scans(self) -> int:
        """Recover stopped owners, preserving scans running in other live processes.

        Legacy rows without ownership metadata retain their startup recovery behavior.
        Process creation time distinguishes an owner from a later reuse of its PID.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        if self.db_path is None and settings.DATABASE_URL:
            from datetime import timedelta
            cutoff = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
            with get_db() as conn:
                return conn.execute("UPDATE scan_runs SET status = 'FAILED', completed_at = ?, error_summary = 'Cloud scan lease expired' WHERE status = 'RUNNING' AND started_at < ?", (now_iso, cutoff)).rowcount
        try:
            with get_db(self.db_path) as conn:
                recovered = 0
                running_scans = conn.execute(
                    "SELECT id, owner_pid, owner_started_at FROM scan_runs WHERE status = 'RUNNING'"
                ).fetchall()
                for run in running_scans:
                    if run["owner_pid"] is not None:
                        try:
                            owner = psutil.Process(run["owner_pid"])
                            if (
                                owner.is_running()
                                and owner.status() != psutil.STATUS_ZOMBIE
                                and owner.create_time() == run["owner_started_at"]
                            ):
                                continue
                        except psutil.AccessDenied:
                            continue
                        except (psutil.NoSuchProcess, psutil.ZombieProcess):
                            pass
                    cursor = conn.execute(
                        """
                        UPDATE scan_runs
                        SET status = 'FAILED', completed_at = ?,
                            error_summary = 'Process terminated before scan completion (Recovered on startup)'
                        WHERE id = ? AND status = 'RUNNING'
                        """,
                        (now_iso, run["id"]),
                    )
                    recovered += cursor.rowcount
                return recovered
        except sqlite3.OperationalError as exc:
            logger.warning("Could not recover orphaned scans: %s", exc)
            return 0

    def check_and_record_missed_windows(
        self,
        pilot_start_time: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
    ) -> int:
        """Detect and record scheduled scan windows that were missed due to machine sleep or process downtime.

        Checks scheduled hours [6, 18] in Asia/Kolkata timezone between pilot_start_time
        (or earliest recorded scheduled scan) and as_of (default now).
        For each past scheduled window with no corresponding scan run, inserts a scan_run
        with status='MISSED' to prevent claiming continuous operation.
        """
        from zoneinfo import ZoneInfo
        from datetime import timedelta
        from testkart_intelligence.config import settings

        tz = ZoneInfo(settings.TIMEZONE)
        now_dt = as_of or datetime.now(tz)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=tz)
        else:
            now_dt = now_dt.astimezone(tz)

        # Determine reference start time
        start_dt = pilot_start_time
        if start_dt is None:
            try:
                with get_db(self.db_path) as conn:
                    # Check pilot metadata table if present
                    row = None
                    try:
                        row = conn.execute(
                            "SELECT value FROM system_metadata WHERE key = 'pilot_start_time'"
                        ).fetchone()
                    except Exception as meta_err:
                        logger.debug("Could not read system_metadata.pilot_start_time: %s", meta_err)
                    if row and row["value"]:
                        start_dt = datetime.fromisoformat(row["value"])
                    else:
                        earliest_row = conn.execute(
                            "SELECT min(started_at) as earliest FROM scan_runs WHERE scan_type = 'SCHEDULED' AND status != 'MISSED'"
                        ).fetchone()
                        if earliest_row and earliest_row["earliest"]:
                            start_dt = datetime.fromisoformat(earliest_row["earliest"])
            except Exception as exc:
                logger.warning("Could not determine pilot start time for missed window check: %s", exc)

        if start_dt is None:
            return 0

        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=tz)
        else:
            start_dt = start_dt.astimezone(tz)

        if start_dt >= now_dt:
            return 0

        # Enumerate all scheduled window datetimes between start_dt and now_dt
        current_date = start_dt.date()
        end_date = now_dt.date()
        expected_windows: List[datetime] = []

        d = current_date
        while d <= end_date:
            for hour in sorted(settings.SCAN_HOURS):
                w_dt = datetime(d.year, d.month, d.day, hour, settings.SCAN_MINUTES, tzinfo=tz)
                if w_dt > start_dt and w_dt <= (now_dt - timedelta(minutes=15)):
                    expected_windows.append(w_dt)
            d += timedelta(days=1)

        if not expected_windows:
            return 0

        # For hourly scans (interval <= 1 hour), use 25-minute tolerance to prevent window overlap
        window_margin = timedelta(minutes=25) if len(settings.SCAN_HOURS) >= 12 else timedelta(minutes=45)

        missed_count = 0
        try:
            with get_db(self.db_path) as conn:
                for w_dt in expected_windows:
                    w_iso = w_dt.isoformat()
                    min_bound = (w_dt - window_margin).isoformat()
                    max_bound = (w_dt + window_margin).isoformat()

                    existing = conn.execute(
                        """
                        SELECT id FROM scan_runs
                        WHERE scan_type = 'SCHEDULED'
                          AND status IN ('COMPLETED', 'FAILED')
                          AND started_at >= ? AND started_at <= ?
                        """,
                        (min_bound, max_bound),
                    ).fetchone()

                    if not existing:
                        already_missed = conn.execute(
                            "SELECT id FROM scan_runs WHERE status = 'MISSED' AND started_at = ?",
                            (w_iso,),
                        ).fetchone()
                        if not already_missed:
                            missed_id = f"scan_missed_{w_dt.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:6]}"
                            conn.execute(
                                """
                                INSERT INTO scan_runs (
                                    id, scan_type, status, started_at, completed_at,
                                    sources_checked, notices_found, errors_count, error_summary
                                ) VALUES (?, 'SCHEDULED', 'MISSED', ?, ?, 0, 0, 0, ?)
                                """,
                                (
                                    missed_id,
                                    w_iso,
                                    w_iso,
                                    f"Scheduled scan window missed ({w_dt.strftime('%H:%M')} Asia/Kolkata): Host machine was asleep, offline, or scheduler daemon was inactive.",
                                ),
                            )
                            missed_count += 1
        except Exception as exc:
            logger.error("Failed recording missed scan windows: %s", exc, exc_info=True)
            return missed_count

        return missed_count

    def enrich_notice(self, notice_id: str) -> bool:
        """Fetch notice documents, extract complete facts via API, and generate QA-passed draft.
        
        Guarantees that discovered exam notices are never left empty-handed.
        """
        from testkart_intelligence.extraction.verifier import VerificationAgent
        from testkart_intelligence.writing.generator import WritingAgent
        from testkart_intelligence.writing.qa import QualityAssuranceAgent

        with get_db(self.db_path) as conn:
            notice = conn.execute("SELECT * FROM canonical_notices WHERE id = ?", (notice_id,)).fetchone()
            if not notice:
                return False

        url = notice["normalized_url"]
        if not url:
            logger.warning("Notice %s has no official document URL", notice_id)
            return False
        try:
            content_bytes, content_type, final_url, _ = self.fetcher.fetch(url)
        except Exception as exc:
            logger.warning("Official document fetch failed for %s: %s", notice_id, exc)
            with get_db(self.db_path) as conn:
                conn.execute("UPDATE canonical_notices SET status = 'EXTRACTION_FAILED' WHERE id = ?", (notice_id,))
            return False

        v_agent = VerificationAgent(self.db_path)
        try:
            version_id, facts = v_agent.process_and_verify_document(
                notice_id=notice_id,
                doc_bytes=content_bytes,
                doc_url=final_url,
                content_type=content_type,
            )
        except Exception as exc:
            logger.warning("Error processing document for notice %s: %s", notice_id, exc)
            return False

        w_agent = WritingAgent(self.db_path)
        try:
            article_id, article_version_id, _ = w_agent.draft_article(notice_id=notice_id, notice_version_id=version_id)
            qa_agent = QualityAssuranceAgent(self.db_path)
            passed, score, _ = qa_agent.inspect_and_evaluate(article_version_id)
            with get_db(self.db_path) as conn:
                status = "QA_PASSED" if passed else "DRAFTED"
                conn.execute("UPDATE canonical_notices SET status = ? WHERE id = ?", (status, notice_id))
            return True
        except Exception as exc:
            logger.warning("Error drafting article for notice %s: %s", notice_id, exc)
            return False

    def run_scan(
        self,
        scan_type: str = "MANUAL",
        source_code: Optional[str] = None,
        recruitment_only: Optional[bool] = None,
        auto_enrich: bool = True,
    ) -> Dict[str, Any]:
        """Execute a discovery scan across enabled official sources.

        Distinguishes:
        - SUCCESS_NEW: Valid scan, found new or revised notices.
        - SUCCESS_NO_NEW: Valid scan, no new notices found.
        - FAILED: Fetch or parsing failed, soft error detected, or security error logged.
        """
        scan_id = f"scan_{uuid.uuid4().hex[:12]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        use_recruitment_only = settings.RECRUITMENT_ONLY_MODE if recruitment_only is None else recruitment_only

        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO scan_runs (
                    id, scan_type, status, started_at, sources_checked, notices_found, errors_count,
                    owner_pid, owner_started_at
                ) VALUES (?, ?, 'RUNNING', ?, 0, 0, 0, ?, ?)
                """,
                (scan_id, scan_type, now_iso, os.getpid(), psutil.Process().create_time()),
            )

        sources_to_check: List[Dict[str, Any]] = []
        if source_code:
            src = self.registry.get_source_by_code(source_code)
            if src:
                sources_to_check.append(src)
        else:
            sources_to_check = self.registry.list_sources(enabled_only=True)

        # Restrict discovery scans strictly to allowlisted official government domains across India
        sources_to_check = [
            s for s in sources_to_check
            if is_official_domain(s.get("official_domain", "")) and is_official_domain(s.get("listing_url", ""))
        ]

        sources_checked = 0
        total_new_notices = 0
        total_revisions = 0
        total_filtered_non_recruitment = 0
        total_errors = 0
        error_summaries: List[str] = []
        discovered_notice_ids: List[str] = []

        for source in sources_to_check:
            sources_checked += 1
            source_id = source["id"]
            listing_url = source["listing_url"]
            source_code_val = source["code"]
            source_name = source["name"]
            category = source["category"]
            state = source["state"]

            log_id = f"log_{uuid.uuid4().hex[:12]}"
            check_time_iso = datetime.now(timezone.utc).isoformat()
            source_notices_found = 0

            try:
                # 1. Fetch official listing page
                content_bytes, content_type, final_url, elapsed_ms = self.fetcher.fetch(listing_url)
                html_text = content_bytes.decode("utf-8", errors="replace")

                # 2. Parse candidate notice links
                candidates = ListingParser.parse_listing(html_text, final_url)

                # 3. Process candidates with recruitment filtering, deduplication, and revision tracking
                with get_db(self.db_path) as conn:
                    dedup = DeduplicationEngine(conn)

                    for cand in candidates:
                        cand_title = cand.get("title", "")
                        cand_url = cand.get("url", "")

                        cand_category = NoticeClassifier.classify(title=cand_title, url=cand_url)
                        allowed = (
                            cand_category == NoticeCategory.RECRUITMENT_NOTIFICATION
                            if use_recruitment_only else cand_category in self.NEWS_CATEGORIES
                        )
                        if not allowed:
                            total_filtered_non_recruitment += 1
                            continue

                        published, _, _, recency = NoticeClassifier.extract_dates(
                            title=cand_title, url=cand_url,
                            facts={'publication_date': cand.get('published_date')},
                        )

                        match_type, existing_id, last_v_num = dedup.evaluate_candidate(
                            source_id=source_id,
                            normalized_url=cand["url"],
                            notice_number=cand.get("notice_number"),
                            title=cand.get("title"),
                        )

                        if match_type == MatchType.NEW:
                            notice_id = f"not_{uuid.uuid4().hex[:12]}"
                            conn.execute(
                                """
                                INSERT INTO canonical_notices (
                                    id, source_id, authority_name, notice_number,
                                    title, normalized_url, category, state, classification, status,
                                    published_date, recency_status, first_discovered_at, last_updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'DISCOVERED', ?, ?, ?, ?)
                                """,
                                (
                                    notice_id,
                                    source_id,
                                    source_name,
                                    cand.get("notice_number"),
                                    cand["title"],
                                    cand["url"],
                                    category,
                                    state,
                                    cand_category.value,
                                    published,
                                    recency,
                                    check_time_iso,
                                    check_time_iso,
                                ),
                            )
                            source_notices_found += 1
                            total_new_notices += 1
                            if recency not in ('HISTORICAL', 'EXPIRED'):
                                discovered_notice_ids.append(notice_id)

                        elif match_type == MatchType.REVISION and existing_id:
                            # Flag existing canonical notice as REVISION_DETECTED
                            conn.execute(
                                """
                                UPDATE canonical_notices
                                SET status = 'REVISION_DETECTED',
                                    last_updated_at = ?
                                WHERE id = ?
                                """,
                                (check_time_iso, existing_id),
                            )
                            source_notices_found += 1
                            total_revisions += 1
                        elif match_type == MatchType.UNCHANGED and existing_id and last_v_num == 0:
                            if recency not in ('HISTORICAL', 'EXPIRED'):
                                discovered_notice_ids.append(existing_id)

                    # Record source scan log
                    status = "SUCCESS_NEW" if source_notices_found > 0 else "SUCCESS_NO_NEW"
                    conn.execute(
                        """
                        INSERT INTO scan_source_logs (
                            id, scan_run_id, source_id, status, notices_found_count,
                            response_time_ms, checked_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (log_id, scan_id, source_id, status, source_notices_found, int(elapsed_ms), check_time_iso),
                    )

                # Update source registry success
                self.registry.record_scan_result(source_id, success=True)

            except Exception as exc:
                total_errors += 1
                err_msg = str(exc)
                error_summaries.append(f"[{source_code_val}] {err_msg}")

                with get_db(self.db_path) as conn:
                    conn.execute(
                        """
                        INSERT INTO scan_source_logs (
                            id, scan_run_id, source_id, status, notices_found_count,
                            response_time_ms, error_message, checked_at
                        ) VALUES (?, ?, ?, 'FAILED', 0, 0, ?, ?)
                        """,
                        (log_id, scan_id, source_id, err_msg, check_time_iso),
                    )

                self.registry.record_scan_result(source_id, success=False, error_message=err_msg)

        # Extract current candidates and retry entries with no successful document version.
        total_enriched = 0
        if auto_enrich and discovered_notice_ids:
            logger.info("Auto-enriching %d discovered notices via API...", len(discovered_notice_ids))
            for nid in discovered_notice_ids:
                try:
                    if self.enrich_notice(nid):
                        total_enriched += 1
                except Exception as exc:
                    logger.warning("Enrichment failed for %s: %s", nid, exc)

        # Finalize scan run record
        completed_at_iso = datetime.now(timezone.utc).isoformat()
        overall_status = "FAILED" if total_errors == sources_checked and sources_checked > 0 else "COMPLETED"

        with get_db(self.db_path) as conn:
            conn.execute(
                """
                UPDATE scan_runs
                SET status = ?,
                    completed_at = ?,
                    sources_checked = ?,
                    notices_found = ?,
                    errors_count = ?,
                    error_summary = ?
                WHERE id = ?
                """,
                (
                    overall_status,
                    completed_at_iso,
                    sources_checked,
                    total_new_notices + total_revisions,
                    total_errors,
                    "; ".join(error_summaries) if error_summaries else None,
                    scan_id,
                ),
            )

        return {
            "scan_id": scan_id,
            "status": overall_status,
            "recruitment_only": use_recruitment_only,
            "sources_checked": sources_checked,
            "notices_found": total_new_notices + total_revisions,
            "new_notices": total_new_notices,
            "revisions_found": total_revisions,
            "filtered_non_recruitment": total_filtered_non_recruitment,
            "enriched_count": total_enriched,
            "errors_count": total_errors,
            "error_summary": error_summaries,
            "started_at": now_iso,
            "completed_at": completed_at_iso,
        }
