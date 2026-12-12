"""One-click recruitment discovery uses bounded, verified per-site requests."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from testkart_intelligence.api.app import app
from testkart_intelligence.config import settings
from testkart_intelligence.database.connection import get_db, init_db
from testkart_intelligence.discovery.fetcher import FetchError, SafeFetcher
from testkart_intelligence.registry.service import seed_sources_if_empty


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, 'DATABASE_PATH', tmp_path / 'manual.db')
    init_db()
    with get_db() as conn:
        seed_sources_if_empty(conn)
    with TestClient(app) as test_client:
        yield test_client


def test_scan_control_is_available_on_dashboard_and_notices(client):
    for path in ('/', '/editorial/notices', '/editorial/scans'):
        response = client.get(path)
        assert response.status_code == 200
        assert 'Scan All Recruitment Sites' in response.text
        assert 'recruitmentScanStatus' in response.text


def test_scan_plan_omits_disabled_unverified_and_external_sites(client):
    with get_db() as conn:
        conn.execute("UPDATE official_sources SET enabled = 0 WHERE code = 'SSC'")
        conn.execute("UPDATE official_sources SET verification_status = 'UNVERIFIED' WHERE code = 'UPSC'")
        conn.execute("UPDATE official_sources SET listing_url = 'https://example.com/list' WHERE code = 'IBPS'")
    response = client.get('/api/editorial/scans/recruitment/sources')
    assert response.status_code == 200
    sources = response.json()
    codes = {source['code'] for source in sources}
    assert 'TNPSC' in codes
    assert not {'SSC', 'UPSC', 'IBPS'} & codes
    assert all(set(source) == {'code', 'name'} for source in sources)


def test_scan_request_enforces_recruitment_scope_and_closes_connections(client, monkeypatch):
    engine = MagicMock()
    engine.run_scan.return_value = {'sources_checked': 1, 'errors_count': 0, 'new_notices': 2}
    monkeypatch.setattr('testkart_intelligence.api.app.DiscoveryEngine', MagicMock(return_value=engine))
    close = MagicMock()
    monkeypatch.setattr(SafeFetcher, 'close', close)
    result = client.post('/api/editorial/scans/recruitment/SSC')
    assert result.status_code == 200
    engine.run_scan.assert_called_once_with(
        scan_type='MANUAL', source_code='SSC', recruitment_only=True, auto_enrich=False,
    )
    close.assert_called_once()
    assert result.json()['source_code'] == 'SSC'


def test_unavailable_source_cannot_be_scanned(client, monkeypatch):
    engine = MagicMock()
    monkeypatch.setattr('testkart_intelligence.api.app.DiscoveryEngine', engine)
    with get_db() as conn:
        conn.execute("UPDATE official_sources SET enabled = 0 WHERE code = 'SSC'")
    for code in ('SSC', 'NOT_A_SOURCE'):
        assert client.post('/api/editorial/scans/recruitment/' + code).status_code == 404
    engine.assert_not_called()


def test_click_scan_filters_results_and_repeat_adds_no_duplicates(client, monkeypatch):
    calls = []
    def fetch(self, url):
        calls.append(url)
        return (b'''<main>
            <a href="https://ssc.gov.in/recruitment-2027.pdf">Combined Higher Secondary Level Recruitment 2027</a>
            <a href="https://ssc.gov.in/result-2027.pdf">Combined Higher Secondary Level Examination Result 2027</a>
            </main>''', 'text/html', url, 5.0)
    monkeypatch.setattr(SafeFetcher, 'fetch', fetch)
    first = client.post('/api/editorial/scans/recruitment/SSC').json()
    second = client.post('/api/editorial/scans/recruitment/SSC').json()
    assert first['new_notices'] == 1
    assert first['filtered_non_recruitment'] == 1
    assert second['new_notices'] == 0
    assert first['errors_count'] == second['errors_count'] == 0
    assert len(calls) == 2  # Listings only; no PDF/OCR work in a scan request.
    with get_db() as conn:
        assert conn.execute('SELECT count(*) FROM canonical_notices').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM notice_versions').fetchone()[0] == 0
    assert 'Combined Higher Secondary Level Recruitment 2027' in client.get('/editorial/notices?view=recruitment').text


def test_failed_portal_is_reported_in_scan_log(client, monkeypatch):
    def fetch(self, url):
        raise FetchError('Official site unavailable')
    monkeypatch.setattr(SafeFetcher, 'fetch', fetch)
    response = client.post('/api/editorial/scans/recruitment/SSC')
    assert response.status_code == 200
    result = response.json()
    assert result['status'] == 'FAILED'
    assert result['errors_count'] == 1
    assert result['new_notices'] == 0
    with get_db() as conn:
        assert conn.execute('SELECT status FROM scan_runs WHERE id = ?', (result['scan_id'],)).fetchone()[0] == 'FAILED'
