"""Regression coverage for unsupported AI facts and provider failures."""

import httpx
import pytest

from testkart_intelligence.config import settings
from testkart_intelligence.extraction.ai_extractor import GeminiFactExtractorAdapter
from testkart_intelligence.extraction.fact_extractor import FactExtractor


TEXT = "Official recruitment notice. Closing date for online applications: 15 December 2026."


@pytest.fixture
def adapter():
    return GeminiFactExtractorAdapter(api_key="test-key", model="configured-model")


def response_fact(**overrides):
    fact = {
        "fact_type": "application_end_date",
        "fact_value": "15 December 2026",
        "normalized_value": "2099-01-01",
        "evidence_text": "Closing date for online applications: 15 December 2026.",
        "page_number": 2,
        "confidence": 0.99,
    }
    fact.update(overrides)
    return fact


def test_ai_suggestion_preserves_source_page_and_requires_confirmation(adapter, monkeypatch):
    monkeypatch.setattr(adapter, "_call_gemini_json", lambda prompt: {"facts": [response_fact()]})
    facts = adapter.extract_facts(TEXT, "SSC", "Recruitment", pages=[{"page_number": 2, "text": TEXT}])
    assert len(facts) == 1
    assert facts[0].page_number == 2
    assert facts[0].status == "UNVERIFIED"
    assert facts[0].normalized_value == "2026-12-15"


@pytest.mark.parametrize("item", [
    response_fact(fact_value="16 December 2026"),
    response_fact(evidence_text="Invented closing date: 15 December 2026."),
    response_fact(page_number=1),
    response_fact(page_number=True),
    response_fact(page_number="invalid"),
    response_fact(fact_value=None),
    response_fact(evidence_text=None),
    response_fact(fact_type="made_up_field"),
    None,
])
def test_ai_rejects_unsupported_and_malformed_facts(adapter, monkeypatch, item):
    monkeypatch.setattr(adapter, "_call_gemini_json", lambda prompt: {"facts": [item]})
    assert adapter.extract_facts(TEXT, "SSC", "Recruitment", pages=[{"page_number": 2, "text": TEXT}]) == []


def test_enrichment_outage_does_not_invent_defaults(adapter, monkeypatch):
    monkeypatch.setattr(adapter, "_call_gemini_json", lambda prompt: None)
    assert adapter.enrich_recruitment_intel("SSC", "Recruitment", TEXT) == []
    assert GeminiFactExtractorAdapter(api_key="").enrich_recruitment_intel("SSC", "Recruitment", TEXT) == []


def test_gemini_uses_configured_model_and_header_only_key(adapter, monkeypatch):
    def respond(request):
        assert request.url.path.endswith("/configured-model:generateContent")
        assert request.url.query == b""
        assert request.headers["x-goog-api-key"] == "test-key"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"facts": []}'}]}}]})

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr("testkart_intelligence.extraction.ai_extractor.httpx.Client", lambda **kwargs: client)
    assert adapter._call_gemini_json("Extract source facts") == {"facts": []}


def test_deterministic_provider_does_not_call_gemini_with_configured_key(monkeypatch):
    monkeypatch.setattr(settings, "AI_PROVIDER", "deterministic")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "configured-key")

    def unexpected_call(*args, **kwargs):
        pytest.fail("Deterministic extraction called Gemini")

    monkeypatch.setattr(GeminiFactExtractorAdapter, "extract_facts", unexpected_call)
    facts = FactExtractor.extract_from_pages(
        [{"page_number": 1, "text": TEXT}], "SSC", "Recruitment", "https://ssc.gov.in/notice.pdf"
    )
    assert facts
