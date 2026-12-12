"""Pytest test suite configuration."""

import sys
if sys.platform == "win32" and sys.version_info >= (3, 13):
    sys.modules["_asyncio"] = None

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import httpx
import pytest

# Prevent Python 3.13 Windows asyncio task name logging crash
logging.logAsyncioTasks = False


@pytest.fixture(autouse=True)
def require_mocked_external_http(monkeypatch):
    """Keep regression runs independent of live government portals and API credentials."""
    original_send = httpx.Client.send

    def send(client, request, *args, **kwargs):
        local_hosts = {"localhost", "127.0.0.1", "::1", "testserver"}
        if request.url.host not in local_hosts and not isinstance(client._transport, httpx.MockTransport):
            pytest.fail(f"External HTTP request needs a mocked transport in this test: {request.url.host}")
        return original_send(client, request, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", send)


def pytest_configure(config):
    """Keep default API/CLI runtime writes and subprocesses inside a disposable directory."""
    config._agent_test_runtime = TemporaryDirectory(prefix="testkart-tests-")
    runtime_dir = Path(config._agent_test_runtime.name)
    overrides = {
        "TESTKART_DATA_DIR": str(runtime_dir),
        "TESTKART_DOCUMENTS_DIR": str(runtime_dir / "documents"),
        "TESTKART_DATABASE_PATH": str(runtime_dir / "testkart.db"),
        "TESTKART_ENABLE_BACKGROUND_SCHEDULER": "false",
        "TESTKART_AI_PROVIDER": "deterministic",
        "TESTKART_GEMINI_API_KEY": "",
        "TESTKART_DATABASE_URL": "",
        "TESTKART_DATABASE_AUTH_TOKEN": "",
        "TESTKART_OCR_ENGINE": "stub",
    }
    config._agent_original_env = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)

    from testkart_intelligence.database.connection import init_db, get_db
    from testkart_intelligence.registry.service import seed_sources_if_empty

    init_db()
    with get_db() as conn:
        seed_sources_if_empty(conn)


def pytest_unconfigure(config):
    for key, value in getattr(config, "_agent_original_env", {}).items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    runtime = getattr(config, "_agent_test_runtime", None)
    if runtime is not None:
        runtime.cleanup()
