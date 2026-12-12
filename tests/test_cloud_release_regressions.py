"""Live failures: admission false positives and OCR retries of immutable sources."""

import pytest

from testkart_intelligence.classification.classifier import NoticeCategory, NoticeClassifier
from testkart_intelligence.config import settings
from testkart_intelligence.database.connection import get_db, init_db
from testkart_intelligence.extraction.verifier import VerificationAgent
from testkart_intelligence.registry.service import seed_sources_if_empty


@pytest.mark.parametrize('title', [
    'Inviting Online Applications for Common Management Admission Test(CMAT)-2027',
    'Inviting Applications for Joint Integrated Programme in Management Admission Test (JIPMAT) 2026',
    'National Teachers Eligibility Test (NTET) 2026 Application Form',
    'Biotechnology Eligibility Test (BET) 2026 Applications',
    'Graduate Aptitude Test - Biotechnology (GAT-B) 2026',
    'Inviting Online Applications for Graduate Pharmacy Aptitude Test (GPAT)-2022',
    'Inviting Applications for ICAR [AIEEA(PG) and AICE JRF/SRF(Ph.D)] Entrance Examinations - 2026',
    'Inviting Online Applications for Biomedical Research Eligibility Test (BRET) 2024',
    'Inviting Online Application for IIFT MBA(IB) 2022-24',
    'Inviting Online Application for Lakshmibai National Institute of Physical Education (LNIPE) -2021',
    'For Inviting Online Applications for National Aptitude Test-2021 Pilot Launch',
])
def test_admission_application_is_never_a_recruitment(title):
    assert NoticeClassifier.classify(title=title) == NoticeCategory.ADMISSION_OR_ENTRANCE_EXAM


def test_actual_nta_job_remains_recruitment():
    assert NoticeClassifier.classify(title='Publication of Vacancy Notification for Various Posts in the NTA') == NoticeCategory.RECRUITMENT_NOTIFICATION
    assert NoticeClassifier.classify(title='Admit Card for CMAT 2027') == NoticeCategory.ADMIT_CARD_RELEASE


def test_same_document_can_recover_after_ocr_becomes_available(tmp_path, monkeypatch):
    db = tmp_path / 'retry.db'
    monkeypatch.setattr(settings, 'DATABASE_PATH', db)
    monkeypatch.setattr(settings, 'DOCUMENTS_DIR', tmp_path / 'documents')
    init_db()
    with get_db() as conn:
        seed_sources_if_empty(conn)
        conn.execute("""INSERT INTO canonical_notices (id,source_id,authority_name,title,normalized_url,category,state,status,first_discovered_at,last_updated_at)
            VALUES ('retry','src_ssc','Staff Selection Commission','Scientific Assistant Recruitment 2026','https://ssc.gov.in/retry.pdf','Central','India','DISCOVERED','2026-12-01','2026-12-01')""")
    verifier = VerificationAgent()
    blocked = [{'page_number': 1, 'text': '[SCANNED DOCUMENT: OCR unavailable]', 'is_scanned': True, 'ocr_confidence': 0.0}]
    monkeypatch.setattr(verifier.pdf_extractor, 'extract', lambda _: (blocked[0]['text'], blocked, 1))
    payload = b'%PDF-synthetic-test-image'
    args = ('retry', payload, 'https://ssc.gov.in/retry.pdf', 'application/pdf')
    first, _ = verifier.process_and_verify_document(*args)
    with get_db() as conn:
        assert conn.execute("SELECT status FROM canonical_notices WHERE id='retry'").fetchone()[0] == 'SCANNED_OCR_BLOCKED_FLAGGED_FOR_HUMAN_REVIEW'
    text = 'Staff Selection Commission\nDate of Notification: 01 December 2026\nOpening Date: 02/12/2026\nClosing Date: 24/12/2026\nTotal Vacancies: 12\nAge limit: 18 to 30 years\nApplication Fee: Rs. 200\n'
    good = [{'page_number': 1, 'text': text, 'is_scanned': True, 'ocr_confidence': 0.95}]
    monkeypatch.setattr(verifier.pdf_extractor, 'extract', lambda _: (text, good, 1))
    second, facts = verifier.process_and_verify_document(*args)
    assert second == first
    assert any(f.key == 'total_vacancies' and f.value == '12' for f in facts)
    with get_db() as conn:
        assert conn.execute('SELECT count(*) FROM notice_versions').fetchone()[0] == 1
        assert conn.execute("SELECT status FROM canonical_notices WHERE id='retry'").fetchone()[0] == 'SCANNED_OCR_PROCESSED'
