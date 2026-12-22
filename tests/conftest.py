import http.client
import urllib.request

import pytest

from gigflow import db


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test reaches the web: a test that needs a page sets its own fake."""
    def refuse(*args, **kwargs):
        raise OSError("no network in tests")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", refuse)


@pytest.fixture(autouse=True)
def no_real_settings(monkeypatch, tmp_path):
    """No test reads the settings of the machine it runs on (~/.gigflow.toml, the environment): a test that needs
    settings sets its own."""
    monkeypatch.setenv("GIGFLOW_CONFIG", str(tmp_path / "no-settings.toml"))
    for name in ("GIGFLOW_DATA", "GIGFLOW_WORKSPACE", "GIGFLOW_SEARCH_ROOT", "JOB_AGENT_DATA", "JOB_AGENT_SEARCH_ROOT",
                 "JOB_AGENT_CONFIG", "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL_ID",
                 "GIGFLOW_BRIEFING_NAMES"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()
