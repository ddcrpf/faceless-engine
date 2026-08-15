from __future__ import annotations

import datetime as dt
import os
import threading
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select

from engine import pipeline, schema
from engine.states import State

pytestmark = pytest.mark.postgres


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


def _seed(engine, *, attempts: int = 0) -> str:
    channel_id = f"pg-{uuid4().hex[:8]}"
    topic_id = f"topic-{uuid4().hex[:8]}"
    video_id = f"video-{uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.execute(
            schema.channels.insert().values(
                id=channel_id,
                display_name="Postgres lease test",
                niche_key=f"niche-{uuid4().hex[:8]}",
                platform_accounts={},
                active=True,
            )
        )
        conn.execute(
            schema.topics.insert().values(
                id=topic_id,
                channel_id=channel_id,
                batch_id="test",
                title="Lease test",
                angle="concurrency",
                form_key="test",
            )
        )
        conn.execute(
            schema.videos.insert().values(
                id=video_id,
                channel_id=channel_id,
                topic_id=topic_id,
                state=State.VOICING.value,
                form_key="test",
                attempts=attempts,
            )
        )
    return video_id


def test_two_connections_claim_one_video_once(postgres_engine):
    video_id = _seed(postgres_engine)
    barrier = threading.Barrier(2)
    results: list[list[pipeline.WorkClaim]] = []

    def run(owner: str) -> None:
        with postgres_engine.begin() as conn:
            barrier.wait(timeout=5)
            results.append(pipeline.claim(conn, limit=1, leased_by=owner))

    threads = [threading.Thread(target=run, args=(f"ticker-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert sorted(len(batch) for batch in results) == [0, 1]
    claims = [claim for batch in results for claim in batch]
    assert {claim.video_id for claim in claims} == {video_id}
    with postgres_engine.begin() as conn:
        row = conn.execute(
            select(schema.videos.c.attempts, schema.videos.c.lease_token).where(
                schema.videos.c.id == video_id
            )
        ).one()
    assert row.attempts == 1
    assert row.lease_token == claims[0].lease_token


def test_expired_lease_can_be_taken_over_but_old_owner_is_stale(postgres_engine):
    video_id = _seed(postgres_engine)
    with postgres_engine.begin() as conn:
        first = pipeline.claim(conn, limit=1, leased_by="ticker-a")[0]
    with postgres_engine.begin() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(lease_expires_at=pipeline._now() - dt.timedelta(seconds=1))
        )
    with postgres_engine.begin() as conn:
        second = pipeline.claim(conn, limit=1, leased_by="ticker-b")[0]
    assert second.lease_token != first.lease_token
    with pytest.raises(pipeline.LeaseLost):
        with postgres_engine.begin() as conn:
            pipeline.transition(conn, first, State.VOICE_REVIEW)


def test_active_final_attempt_is_not_swept_until_expiry(postgres_engine):
    video_id = _seed(postgres_engine, attempts=pipeline.MAX_ATTEMPTS - 1)
    with postgres_engine.begin() as conn:
        claim = pipeline.claim(conn, limit=1, leased_by="ticker-a")[0]
    with postgres_engine.begin() as conn:
        assert pipeline.claim(conn, limit=1, leased_by="ticker-b") == []
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.VOICING.value

    with postgres_engine.begin() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(lease_expires_at=pipeline._now() - dt.timedelta(seconds=1))
        )
    with postgres_engine.begin() as conn:
        assert pipeline.claim(conn, limit=1, leased_by="ticker-b") == []
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.FAILED.value
    assert claim.lease_token
