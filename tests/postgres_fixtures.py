from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine

from engine import pipeline, schema


@pytest.fixture()
def postgres_engine(monkeypatch):
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    engine = create_engine(url, pool_pre_ping=True)
    schema.metadata.drop_all(engine)
    schema.metadata.create_all(engine)
    monkeypatch.setattr(pipeline, "is_postgres", lambda: True)
    yield engine
    schema.metadata.drop_all(engine)
    engine.dispose()
