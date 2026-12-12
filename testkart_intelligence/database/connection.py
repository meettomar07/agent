"""Database connection and lifecycle management for Testkart Intelligence."""

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional, Union
from testkart_intelligence.config import settings


SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
_remote_transaction_lock = threading.RLock()


def get_connection(db_path: Optional[Union[Path, str]] = None) -> sqlite3.Connection:
    """Create a configured sqlite3 connection with WAL mode and foreign keys enabled."""
    if db_path is None and settings.DATABASE_URL:
        from testkart_intelligence.database.remote import connect_remote
        conn = connect_remote(settings.DATABASE_URL, settings.DATABASE_AUTH_TOKEN)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn
    target_path = Path(db_path) if db_path else settings.DATABASE_PATH
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
    except (OSError, PermissionError):
        pass

    conn = sqlite3.connect(
        str(target_path),
        timeout=30.0,
        detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
    except sqlite3.OperationalError:
        conn.execute("PRAGMA journal_mode = DELETE;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    return conn


@contextmanager
def get_db(db_path: Optional[Union[Path, str]] = None) -> Generator[sqlite3.Connection, None, None]:
    """Context manager for managing transactions with automatic commit/rollback."""
    if db_path is None and settings.DATABASE_URL:
        # The native driver's blocking network calls hold Python's GIL. A second
        # thread waiting for a write lock can otherwise prevent the first thread
        # from committing until Turso expires its transaction. Keep local remote
        # transactions sequential; portal HTTP fetches remain outside this lock.
        with _remote_transaction_lock:
            with _transaction(db_path) as conn:
                yield conn
        return
    with _transaction(db_path) as conn:
        yield conn


@contextmanager
def _transaction(db_path):
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[Union[Path, str]] = None) -> None:
    """Initialize database tables and indexes from schema.sql."""
    with get_db(db_path) as conn:
        if db_path is None and settings.DATABASE_URL:
            try:
                marker = conn.execute("SELECT value FROM system_metadata WHERE key = 'cloud_schema_version'").fetchone()
                if marker and marker[0] == '2':
                    return
            except sqlite3.OperationalError:
                pass
        scan_columns = {row["name"] for row in conn.execute("PRAGMA table_info(scan_runs)")}
        if scan_columns:
            for column, sql_type in (("owner_pid", "INTEGER"), ("owner_started_at", "REAL")):
                if column not in scan_columns:
                    conn.execute(f"ALTER TABLE scan_runs ADD COLUMN {column} {sql_type}")

        # Migration: Ensure canonical_notices has triage & recency columns if table was created earlier
        try:
            existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(canonical_notices)").fetchall()}
            if existing_cols:
                migrations = [
                    ("published_date", "TEXT"),
                    ("application_start_date", "TEXT"),
                    ("application_end_date", "TEXT"),
                    ("recency_status", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                    ("triage_flag", "TEXT NOT NULL DEFAULT 'NONE'"),
                    ("triage_notes", "TEXT"),
                    ("parent_notice_id", "TEXT REFERENCES canonical_notices(id)"),
                    ("relation_type", "TEXT"),
                    ("relation_confidence", "REAL"),
                ]
                for col_name, col_type in migrations:
                    if col_name not in existing_cols:
                        conn.execute(f"ALTER TABLE canonical_notices ADD COLUMN {col_name} {col_type};")

            # Migration: Ensure extracted_facts has editorial correction & confirmation columns
            existing_fact_cols = {row["name"] for row in conn.execute("PRAGMA table_info(extracted_facts)").fetchall()}
            if existing_fact_cols:
                fact_migrations = [
                    ("normalized_value", "TEXT"),
                    ("extraction_method", "TEXT NOT NULL DEFAULT 'PDF_TEXT'"),
                    ("corrected_value", "TEXT"),
                    ("corrected_by", "TEXT"),
                    ("correction_reason", "TEXT"),
                    ("corrected_at", "TEXT"),
                    ("is_confirmed", "INTEGER NOT NULL DEFAULT 0"),
                    ("confirmed_by", "TEXT"),
                    ("confirmed_at", "TEXT"),
                ]
                for col_name, col_type in fact_migrations:
                    if col_name not in existing_fact_cols:
                        conn.execute(f"ALTER TABLE extracted_facts ADD COLUMN {col_name} {col_type};")

            # Migration: Ensure approval_records has override governance columns
            existing_appr_cols = {row["name"] for row in conn.execute("PRAGMA table_info(approval_records)").fetchall()}
            if existing_appr_cols:
                appr_migrations = [
                    ("is_override", "INTEGER NOT NULL DEFAULT 0"),
                    ("override_reason", "TEXT"),
                    ("unverified_fields_waived", "TEXT"),
                ]
                for col_name, col_type in appr_migrations:
                    if col_name not in existing_appr_cols:
                        conn.execute(f"ALTER TABLE approval_records ADD COLUMN {col_name} {col_type};")
        except Exception:
            pass

        with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
            schema_sql = f.read()
        if db_path is None and settings.DATABASE_URL:
            schema_sql = schema_sql.replace("PRAGMA journal_mode = WAL;", "")
        conn.executescript(schema_sql)
        if db_path is None and settings.DATABASE_URL:
            from datetime import datetime, timezone
            conn.execute("INSERT INTO system_metadata(key, value, updated_at) VALUES ('cloud_schema_version', '2', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at", (datetime.now(timezone.utc).isoformat(),))
