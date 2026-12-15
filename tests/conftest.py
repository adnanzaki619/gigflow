import urllib.request

import pytest

from job_agent import db


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test reaches the web: a test that needs a page sets its own fake."""
    def refuse(*args, **kwargs):
        raise OSError("no network in tests")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()
