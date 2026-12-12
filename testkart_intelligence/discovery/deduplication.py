"""Multi-factor notice deduplication and revision detection."""

import sqlite3
import re
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class MatchType(str, Enum):
    NEW = "NEW"
    UNCHANGED = "UNCHANGED"
    REVISION = "REVISION"


class DeduplicationEngine:
    """Evaluates candidate notices against existing database records to prevent duplicates and detect revisions."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def evaluate_candidate(
        self,
        source_id: str,
        normalized_url: str,
        notice_number: Optional[str] = None,
        title: Optional[str] = None,
        new_doc_hash: Optional[str] = None,
    ) -> Tuple[MatchType, Optional[str], Optional[int]]:
        """Evaluate a candidate notice against existing records.

        Returns:
            Tuple of (MatchType, existing_canonical_notice_id, latest_version_number)
        """
        existing_notice = None

        # Check 1: Match by exact normalized URL under same authority
        cursor = self.conn.execute(
            """
            SELECT id, notice_number, title
            FROM canonical_notices
            WHERE source_id = ? AND normalized_url = ?
            """,
            (source_id, normalized_url),
        )
        existing_notice = cursor.fetchone()

        # Advertisement numbers are shared by results, interviews and corrigenda.
        # An alternate URL needs the same document hash or a matching title as well.
        if not existing_notice and new_doc_hash:
            existing_notice = self.conn.execute(
                """SELECT cn.id, cn.notice_number, cn.title
                   FROM canonical_notices cn JOIN notice_versions nv ON nv.notice_id = cn.id
                   WHERE cn.source_id = ? AND nv.document_hash = ? LIMIT 1""",
                (source_id, new_doc_hash),
            ).fetchone()
        if not existing_notice and title:
            clean_title = re.sub(r"[^\w]+", " ", title.lower()).strip()
            clean_number = re.sub(r"[^a-z0-9]", "", (notice_number or "").lower())
            for candidate in self.conn.execute(
                "SELECT id, notice_number, title FROM canonical_notices WHERE source_id = ?",
                (source_id,),
            ).fetchall():
                candidate_title = re.sub(r"[^\w]+", " ", candidate["title"].lower()).strip()
                candidate_number = re.sub(r"[^a-z0-9]", "", (candidate["notice_number"] or "").lower())
                compatible_number = not clean_number or not candidate_number or clean_number == candidate_number
                if len(clean_title) >= 15 and clean_title == candidate_title and compatible_number:
                    existing_notice = candidate
                    break

        # If no existing notice found, this is completely new
        if not existing_notice:
            return MatchType.NEW, None, None

        canonical_id = existing_notice["id"]

        # Fetch latest version for this notice
        v_cursor = self.conn.execute(
            """
            SELECT version_number, document_hash
            FROM notice_versions
            WHERE notice_id = ?
            ORDER BY version_number DESC
            LIMIT 1
            """,
            (canonical_id,),
        )
        latest_version = v_cursor.fetchone()

        if not latest_version:
            # Notice exists in canonical_notices but no document version recorded yet
            return MatchType.UNCHANGED, canonical_id, 0

        latest_v_num = latest_version["version_number"]
        latest_hash = latest_version["document_hash"]

        # If new document hash is provided, compare hashes
        if new_doc_hash:
            if new_doc_hash == latest_hash:
                return MatchType.UNCHANGED, canonical_id, latest_v_num
            else:
                # Document content has changed -> Revised notification!
                return MatchType.REVISION, canonical_id, latest_v_num

        # Without document hash, if URL/notice_number matched existing notice, consider unchanged
        return MatchType.UNCHANGED, canonical_id, latest_v_num
