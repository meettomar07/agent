"""Shared-primary contracts, cold-cache recovery and transactions with real libSQL."""

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from testkart_intelligence.api.app import app
from testkart_intelligence.config import settings
from testkart_intelligence.database.connection import get_db, init_db
from testkart_intelligence.database.documents import archive_document, restore_document
from testkart_intelligence.discovery.fetcher import SafeFetcher
from testkart_intelligence.diagnostics import DiagnosticChecker


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    libsql = pytest.importorskip('libsql')
    real_connect = libsql.connect
    primary = tmp_path / 'primary.db'
    calls = []
    def connect(database, auth_token, timeout):
        assert database == 'libsql://test-primary.turso.io'
        assert auth_token == 'test-token'
        calls.append(database)
        return real_connect(str(primary))
    monkeypatch.setattr(libsql, 'connect', connect)
    monkeypatch.setattr(settings, 'DATABASE_URL', 'libsql://test-primary.turso.io')
    monkeypatch.setattr(settings, 'DATABASE_AUTH_TOKEN', 'test-token')
    monkeypatch.setattr(settings, 'DATABASE_PATH', tmp_path / 'instance-one' / 'cache.db')
    monkeypatch.setattr(settings, 'DATA_DIR', tmp_path / 'instance-one')
    monkeypatch.setattr(settings, 'DOCUMENTS_DIR', tmp_path / 'instance-one' / 'documents')
    init_db()
    return tmp_path, calls


def test_separate_instances_see_the_same_notices_and_deduplicate(cloud, monkeypatch):
    tmp_path, calls = cloud
    html = b'<a href="https://ssc.gov.in/notice-2027.pdf">Scientific Assistant Recruitment 2027</a>'
    monkeypatch.setattr(SafeFetcher, 'fetch', lambda self, url: (html, 'text/html', url, 1.0))
    with TestClient(app) as first:
        assert first.post('/api/editorial/scans/recruitment/SSC').json()['new_notices'] == 1
    monkeypatch.setattr(settings, 'DATABASE_PATH', tmp_path / 'instance-two' / 'cache.db')
    monkeypatch.setattr(settings, 'DOCUMENTS_DIR', tmp_path / 'instance-two' / 'documents')
    with TestClient(app) as second:
        assert 'Scientific Assistant Recruitment 2027' in second.get('/editorial/notices?view=recruitment').text
        assert second.post('/api/editorial/scans/recruitment/SSC').json()['new_notices'] == 0
        assert second.get('/api/status').json()['storage']['shared'] is True
    assert not settings.DATABASE_PATH.exists()
    assert len(calls) > 2


def test_shared_transaction_rolls_back_on_failure(cloud):
    with pytest.raises(RuntimeError):
        with get_db() as conn:
            conn.execute("INSERT INTO system_metadata VALUES ('rollback_test', 'bad', 'now')")
            raise RuntimeError('Abort transaction')
    with get_db() as conn:
        assert conn.execute("SELECT 1 FROM system_metadata WHERE key = 'rollback_test'").fetchone() is None


def test_concurrent_cloud_transactions_finish_without_overlapping_writers(cloud):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered = Event()
    release = Event()
    attempted = Event()
    second_entered = Event()

    def first():
        with get_db() as conn:
            conn.execute("INSERT INTO system_metadata VALUES ('first_writer', 'ok', 'now')")
            entered.set()
            assert release.wait(3)

    def second():
        assert entered.wait(3)
        attempted.set()
        with get_db() as conn:
            second_entered.set()
            conn.execute("INSERT INTO system_metadata VALUES ('second_writer', 'ok', 'now')")

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(first), pool.submit(second)
        assert attempted.wait(3)
        try:
            assert not second_entered.wait(0.1)
        finally:
            release.set()
        a.result(timeout=3)
        b.result(timeout=3)
    with get_db() as conn:
        assert conn.execute("SELECT count(*) FROM system_metadata WHERE key IN ('first_writer','second_writer')").fetchone()[0] == 2


def test_archived_bytes_survive_a_missing_instance_cache(cloud):
    content = b'%PDF-test-immutable-bytes' * 60000
    digest = hashlib.sha256(content).hexdigest()
    with get_db() as conn:
        archive_document(conn, content, 'PDF')
    assert not settings.DOCUMENTS_DIR.exists()
    with get_db() as conn:
        path = restore_document(conn, digest)
        assert path.read_bytes() == content
        assert len(conn.execute('SELECT * FROM document_chunks').fetchall()) > 1
        archive_document(conn, content, 'PDF')
        assert conn.execute('SELECT count(*) FROM document_archives').fetchone()[0] == 1


def test_corrupt_archive_is_never_served(cloud):
    content = b'original bytes'
    digest = hashlib.sha256(content).hexdigest()
    with get_db() as conn:
        archive_document(conn, content, 'HTML')
        conn.execute('UPDATE document_chunks SET content = ?', (b'corrupted bytes',))
    with get_db() as conn, pytest.raises(ValueError):
        restore_document(conn, digest)


def test_cloud_diagnostics_use_primary_not_an_instance_file(cloud):
    with TestClient(app):
        checker = DiagnosticChecker()
        assert checker.check_database()['passed']
        assert checker.check_sources_whitelist()['passed']
    assert not settings.DATABASE_PATH.exists()
