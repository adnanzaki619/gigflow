import pytest

from job_agent import db


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()
