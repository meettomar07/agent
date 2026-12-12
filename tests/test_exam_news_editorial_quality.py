"""Editorial acceptance using explicitly synthetic source documents in disposable databases."""

from datetime import datetime, timedelta, timezone

import pytest

from testkart_intelligence.classification.classifier import NoticeCategory, NoticeClassifier
from testkart_intelligence.database.connection import get_db, init_db
from testkart_intelligence.discovery.deduplication import DeduplicationEngine, MatchType
from testkart_intelligence.discovery.engine import DiscoveryEngine
from testkart_intelligence.discovery.fetcher import FetchError
from testkart_intelligence.discovery.parser import extract_advt_number
from testkart_intelligence.editorial.service import EditorialService
from testkart_intelligence.extraction.fact_extractor import FactExtractor
from testkart_intelligence.extraction.verifier import VerificationAgent
from testkart_intelligence.registry.service import seed_sources_if_empty
from testkart_intelligence.writing.generator import WritingAgent
from testkart_intelligence.writing.qa import QualityAssuranceAgent


RECRUITMENT = """<html><main>
<h1>Scientific Assistant Recruitment 2026</h1><p>Notice No. 11/2026</p>
<p>Date of Notification: 01 December 2026</p>
<p>Opening Date: 02/12/2026</p><p>Closing Date: 24/12/2026</p>
<p>Total Vacancies: 12</p><p>Age limit: 18 to 30 years</p>
<p>Application Fee: Rs. 200 for General candidates; SC/ST candidates are exempted.</p>
<p>Selection Process: Interview and Document Verification</p>
<p>Application Mode: Online</p>
<h2>Vacancy Details</h2>
<table><tr><th>Post Name</th><th>Vacancies</th></tr>
<tr><td>Scientific Assistant</td><td>8</td></tr><tr><td>Technical Assistant</td><td>4</td></tr></table>
<h2>Eligibility Criteria</h2>
<table><tr><th>Post Name</th><th>Qualification</th></tr>
<tr><td>Scientific Assistant</td><td>Bachelor's Degree in Physics with laboratory experience</td></tr>
<tr><td>Technical Assistant</td><td>Diploma in Electronics with practical training</td></tr></table>
<h2>Age Relaxations</h2>
<table><tr><th>Category</th><th>Age Relaxation</th></tr>
<tr><td>SC/ST</td><td>5 years</td></tr><tr><td>OBC</td><td>3 years</td></tr></table>
<h2>Selection Process</h2><p>Selection consists of an interview followed by document verification. The authority will prepare a final merit list after verification.</p>
<h2>Exam Pattern</h2><table><tr><th>Subject</th><th>Questions</th><th>Marks</th></tr>
<tr><td>Domain Knowledge</td><td>50</td><td>100</td></tr></table>
<h2>Syllabus</h2><p>The prescribed topics cover laboratory measurements, scientific instruments, experimental methods and basic electronics.</p>
<h2>Salary</h2><p>Scientific Assistants are appointed at Pay Level 6. Technical Assistants are appointed at Pay Level 4 under the notified rules.</p>
<h2>How to Apply</h2><p>Open the official candidate portal and register with the required details. Select the relevant post, upload certificates and submit the completed application.</p>
</main></html>"""


@pytest.fixture
def editorial_env(tmp_path, monkeypatch):
    from testkart_intelligence.config import settings
    db = tmp_path / 'editorial.db'
    monkeypatch.setattr(settings, 'DATABASE_PATH', db)
    monkeypatch.setattr(settings, 'DOCUMENTS_DIR', tmp_path / 'documents')
    init_db(db)
    with get_db(db) as conn:
        seed_sources_if_empty(conn)

    def ingest(identifier, title, html, url=None):
        url = url or f'https://ssc.gov.in/{identifier}.html'
        with get_db(db) as conn:
            conn.execute("""INSERT INTO canonical_notices
                (id, source_id, authority_name, notice_number, title, normalized_url, category,
                 state, status, first_discovered_at, last_updated_at)
                VALUES (?, 'src_ssc', 'Staff Selection Commission', '11/2026', ?, ?,
                        'Central', 'India', 'DISCOVERED', '2020-01-01', '2020-01-01')""",
                (identifier, title, url))
        return VerificationAgent(db).process_and_verify_document(identifier, html.encode(), url, 'text/html')[0]

    return db, ingest


def draft_text(db, identifier):
    article, version, _ = WritingAgent(db).draft_article(identifier)
    with get_db(db) as conn:
        text = conn.execute('SELECT content_markdown FROM article_versions WHERE id = ?', (version,)).fetchone()[0]
    return article, version, text


def test_recruitment_article_retains_post_details_and_source_sections(editorial_env):
    db, ingest = editorial_env
    ingest('recruitment', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    _, version, text = draft_text(db, 'recruitment')
    for required in ('Scientific Assistant | 8', 'Technical Assistant | 4', "Bachelor's Degree in Physics",
                     'Diploma in Electronics', 'SC/ST | 5 years', 'Domain Knowledge | 50 | 100',
                     'laboratory measurements', 'Pay Level 6', 'upload certificates', 'Official source, page 1'):
        assert required in text
    assert '2020-01-01' not in text
    assert 'As per applicable 7th CPC' not in text
    assert 'To Be Announced' not in text
    assert QualityAssuranceAgent(db).inspect_and_evaluate(version)[0]


def test_city_slip_update_uses_pinned_recruitment_background(editorial_env):
    db, ingest = editorial_env
    original_version = ingest('recruitment', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    update = """<main><h1>Exam City Intimation Slip for Scientific Assistant 2026</h1>
    <p>Notice No. 11/2026</p><p>Date of Notification: 10 December 2026</p>
    <p>Exam City Slip Release Date: 10 December 2026</p>
    <p>Date of Examination: 20 December 2026</p>
    <h2>How to Download</h2><p>Open the candidate portal, enter the registration number and date of birth, then download the city intimation slip. Read the reporting instructions before travel.</p></main>"""
    update_version = ingest('city', 'Exam City Intimation Slip for Scientific Assistant 2026', update)
    article, version, text = draft_text(db, 'city')
    assert '10 December 2026' in text
    assert 'Bachelor\'s Degree in Physics' in text
    assert 'https://ssc.gov.in/recruitment.html' in text
    assert 'https://ssc.gov.in/city.html' in text
    assert 'The application closing date is' not in text
    with get_db(db) as conn:
        sources = {row['notice_version_id'] for row in conn.execute('SELECT * FROM article_sources WHERE article_version_id = ?', (version,))}
    assert sources == {original_version, update_version}

    # An edit retains its evidence versions, even after a newer source is ingested.
    VerificationAgent(db).process_and_verify_document('recruitment', RECRUITMENT.replace('Rs. 200', 'Rs. 300').encode(), 'https://ssc.gov.in/recruitment.html', 'text/html')
    editor = EditorialService(db).get_draft_editor(article)
    saved = EditorialService(db).save_draft(article, version, editor['current_version']['title'], text + '\n\nReviewed source details.')
    with get_db(db) as conn:
        copied = {row['notice_version_id'] for row in conn.execute('SELECT * FROM article_sources WHERE article_version_id = ?', (saved['version_id'],))}
    assert copied == sources


def test_schedule_update_preserves_separate_deadlines_and_tentative_papers(editorial_env):
    db, ingest = editorial_env
    html = """<main><h1>Revised Examination Schedule for Teacher Eligibility Test 2026</h1>
    <p>Date of Notification: 30 November 2026</p>
    <p>Opening Date: 28/12/2026</p><p>Closing Date: 05/01/2027</p>
    <p>Last date for online registration: 05/01/2027</p>
    <p>Last date to submit application form: 06/01/2027</p>
    <p>Fee Payment Deadline: 07/01/2027</p>
    <h2>Revised Schedule</h2><p>The revised dates below supersede the earlier schedule. Candidates must use the revised registration and fee deadlines.</p>
    <table><tr><th>Event</th><th>Date</th><th>Status</th></tr>
    <tr><td>Paper I</td><td>6 February 2027</td><td>Tentative</td></tr>
    <tr><td>Paper II</td><td>7 February 2027</td><td>Tentative</td></tr></table></main>"""
    ingest('schedule', 'Revised Examination Schedule for Teacher Eligibility Test 2026', html)
    _, _, text = draft_text(db, 'schedule')
    for value in ('05/01/2027', '06/01/2027', '6 February 2027', '7 February 2027', 'Tentative'):
        assert value in text
    assert '18 to 30' not in text


def test_metadata_only_draft_requires_research(editorial_env):
    db, ingest = editorial_env
    ingest('thin', 'Examination Schedule Update 2026', '<main><h1>Examination Schedule Update 2026</h1><p>Details pending. Further information is awaiting review by the editorial team.</p></main>')
    _, version, text = draft_text(db, 'thin')
    passed, _, checks = QualityAssuranceAgent(db).inspect_and_evaluate(version)
    assert not passed
    assert any(c.rule_name == 'rule_news_substance' and not c.passed for c in checks), text
    assert 'To Be Announced' not in text


@pytest.mark.parametrize('title, expected', [
    ('Recommendation for appointment to Assistant Translator (Advt. 9/3/2023)', NoticeCategory.EXAM_RESULT),
    ('Schedule of personality test for recruitment to Fishery Field Assistant', NoticeCategory.EXAM_DATE_ANNOUNCEMENT),
    ('Edit window for recruitment to WBCS Examination 2026', NoticeCategory.APPLICATION_WINDOW_UPDATE),
    ('Cut-off marks for Assistant Examination 2026', NoticeCategory.CUTOFF_RELEASE),
])
def test_candidate_news_classification(title, expected):
    assert NoticeClassifier.classify(title) == expected


def test_repeated_advertisement_number_preserves_distinct_updates(editorial_env):
    db, ingest = editorial_env
    ingest('recruitment', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    with get_db(db) as conn:
        match, _, _ = DeduplicationEngine(conn).evaluate_candidate('src_ssc', 'https://ssc.gov.in/result.pdf', '11/2026', 'Scientific Assistant Result 2026')
        assert match == MatchType.NEW
        match, identity, _ = DeduplicationEngine(conn).evaluate_candidate('src_ssc', 'https://ssc.gov.in/alternate.html', '11-2026', 'Scientific Assistant Recruitment 2026')
        assert match == MatchType.UNCHANGED and identity == 'recruitment'


def test_notice_number_parser_skips_prose_and_finds_the_actual_number():
    assert extract_advt_number('Important notice regarding Director recruitment, Advt No. 28/2024') == '28/2024'
    assert extract_advt_number('Notice regarding recruitment') is None


def test_public_notice_header_date_wins_over_referenced_older_notice():
    text = 'PUBLIC NOTICE\n04 September 2026\nSubject: Release of Admit Cards\nIn pursuance of Public Notice dated 16 August 2026, candidates can download admit cards.'
    facts = FactExtractor.extract_from_pages([{'page_number': 1, 'text': text}], 'NTA', 'Admit Card Release', 'https://nta.ac.in/notice.pdf')
    assert next(f.value for f in facts if f.key == 'publication_date') == '04 September 2026'


def test_latest_news_excludes_historical_and_undated_notices(editorial_env):
    db, ingest = editorial_env
    ingest('recent', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    ingest('unknown', 'Scientific Assistant Result 2026', '<main><p>Result details for the examination require verification from the original document.</p></main>')
    with get_db(db) as conn:
        conn.execute("UPDATE canonical_notices SET published_date = ? WHERE id = 'recent'", (datetime.now(timezone.utc).date().isoformat(),))
    assert [n['id'] for n in EditorialService(db).list_notices_by_view('news')] == ['recent']
    with get_db(db) as conn:
        conn.execute("UPDATE canonical_notices SET published_date = ?, application_end_date = NULL WHERE id = 'recent'", ((datetime.now(timezone.utc) - timedelta(days=120)).date().isoformat(),))
    assert EditorialService(db).list_notices_by_view('news') == []


def test_fetch_failure_does_not_create_a_synthetic_source(editorial_env, monkeypatch):
    db, ingest = editorial_env
    ingest('recruitment', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    engine = DiscoveryEngine(db)
    with get_db(db) as conn:
        before = conn.execute('SELECT count(*) FROM notice_versions').fetchone()[0]
    def fail_fetch(url):
        raise FetchError('Official portal unavailable')
    monkeypatch.setattr(engine.fetcher, 'fetch', fail_fetch)
    assert engine.enrich_notice('recruitment') is False
    with get_db(db) as conn:
        assert conn.execute('SELECT count(*) FROM notice_versions').fetchone()[0] == before


def test_triage_preserves_review_and_keeps_one_duplicate_representative(editorial_env):
    db, ingest = editorial_env
    ingest('first', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    ingest('copy', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    EditorialService(db).flag_notice_for_review('first', 'MISCLASSIFIED', 'Reviewed by the editor', 'RECRUITMENT_NOTIFICATION', 'reviewer')
    NoticeClassifier.triage_all_notices(db)
    with get_db(db) as conn:
        first = conn.execute("SELECT triage_flag, triage_notes FROM canonical_notices WHERE id = 'first'").fetchone()
        assert first['triage_flag'] == 'MISCLASSIFIED'
        assert first['triage_notes'] == 'Reviewed by the editor'
        assert conn.execute("SELECT count(*) FROM audit_events WHERE action = 'CATALOG_TRIAGED'").fetchone()[0] == 1


def test_date_normalization_never_invents_month_and_day():
    from testkart_intelligence.extraction.date_normalizer import DateNormalizer
    assert DateNormalizer.normalize_single_date('Update 2026') is None
    assert DateNormalizer.normalize_single_date('2026-12-04') == '2026-12-04'
    assert DateNormalizer.normalize_single_date('December 2026') == '2026-12'
    assert DateNormalizer.normalize_single_date('November') is None
    assert DateNormalizer.normalize_single_date('in the month of December 2026') == '2026-12'


def test_same_document_upgrade_preserves_corrections_and_is_idempotent(editorial_env):
    db, ingest = editorial_env
    version = ingest('upgrade', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    with get_db(db) as conn:
        conn.execute("DELETE FROM extracted_facts WHERE notice_version_id = ? AND fact_key LIKE 'content_%'", (version,))
        conn.execute("UPDATE extracted_facts SET corrected_value = '10', verified_status = 'CONFIRMED' WHERE notice_version_id = ? AND fact_key = 'total_vacancies'", (version,))
    agent = VerificationAgent(db)
    args = ('upgrade', RECRUITMENT.encode(), 'https://ssc.gov.in/upgrade.html', 'text/html')
    assert agent.process_and_verify_document(*args)[0] == version
    with get_db(db) as conn:
        count = conn.execute('SELECT count(*) FROM extracted_facts').fetchone()[0]
        assert conn.execute("SELECT count(*) FROM extracted_facts WHERE fact_key LIKE 'content_%'").fetchone()[0] > 0
        assert conn.execute("SELECT corrected_value FROM extracted_facts WHERE fact_key = 'total_vacancies'").fetchone()[0] == '10'
    agent.process_and_verify_document(*args)
    with get_db(db) as conn:
        assert conn.execute('SELECT count(*) FROM extracted_facts').fetchone()[0] == count


def test_dashboard_can_generate_a_reviewable_draft(editorial_env):
    from fastapi.testclient import TestClient
    from testkart_intelligence.api.app import app
    db, ingest = editorial_env
    ingest('dashboard', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    with TestClient(app) as client:
        response = client.post('/api/editorial/notices/dashboard/draft')
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['status'] == 'AWAITING_HUMAN_REVIEW'
        assert client.get('/editorial/articles/' + result['article_id']).status_code == 200
        assert client.post('/api/editorial/notices/missing/draft').status_code == 400


def test_fragmented_source_table_blocks_automated_article_qa(editorial_env):
    db, ingest = editorial_env
    headers = '<th>Post Name</th><th>Vacancies</th>' + '<th></th>' * 11
    cells = '<td>Scientific Assistant</td><td>12</td>' + '<td></td>' * 11
    html = RECRUITMENT.replace('</main>', '<table><tr>' + headers + '</tr><tr>' + cells + '</tr></table></main>')
    ingest('layout', 'Scientific Assistant Recruitment 2026', html)
    _, version, _ = draft_text(db, 'layout')
    passed, _, checks = QualityAssuranceAgent(db).inspect_and_evaluate(version)
    assert not passed
    assert any(c.rule_name == 'rule_source_table_layout' and not c.passed for c in checks)


def test_regenerating_a_draft_invalidates_its_previous_approval(editorial_env):
    db, ingest = editorial_env
    ingest('approved', 'Scientific Assistant Recruitment 2026', RECRUITMENT)
    article, version, _ = draft_text(db, 'approved')
    passed, _, _ = QualityAssuranceAgent(db).inspect_and_evaluate(version)
    assert passed
    with get_db(db) as conn:
        content_hash = conn.execute('SELECT content_hash FROM article_versions WHERE id = ?', (version,)).fetchone()[0]
    approval = EditorialService(db).submit_decision(
        article_id=article, expected_version_id=version, expected_content_hash=content_hash,
        decision='APPROVE', notes='Simulated review of synthetic test source',
    )
    _, fresh, _ = WritingAgent(db).draft_article('approved')
    assert fresh != version
    with get_db(db) as conn:
        assert conn.execute('SELECT status FROM approval_records WHERE id = ?', (approval['approval_id'],)).fetchone()[0] == 'INVALIDATED'
