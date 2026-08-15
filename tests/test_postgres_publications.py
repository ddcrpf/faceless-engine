from __future__ import annotations

import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, select

from engine import schema
from engine.credential_crypto import CredentialCipher
from engine.pipeline import LeaseLost, WorkClaim
from engine.publication_attempts import begin_attempt, mark_live
from engine.publication_resolutions import retry_with_risk
from engine.publication_sessions import store_session_uri
from engine.publications import (
    OperationConflict,
    RemotePublication,
    ensure_operation,
)
from engine.states import State

pytestmark = pytest.mark.postgres


@pytest.fixture()
def postgres_engine():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    engine = create_engine(url, pool_pre_ping=True)
    schema.metadata.drop_all(engine)
    schema.metadata.create_all(engine)
    yield engine
    schema.metadata.drop_all(engine)
    engine.dispose()


def _seed(engine):
    channel_id = f"channel-{uuid.uuid4().hex[:8]}"
    video_id = f"video-{uuid.uuid4().hex[:8]}"
    token = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            schema.channels.insert().values(
                id=channel_id,
                display_name="Publication concurrency",
                niche_key=f"niche-{uuid.uuid4().hex[:8]}",
                platform_accounts={},
                status="ready",
            )
        )
        conn.execute(
            schema.topics.insert().values(
                id=f"topic-{uuid.uuid4().hex[:8]}",
                channel_id=channel_id,
                batch_id="test",
                title="Concurrent publication",
                angle="test",
                form_key="test",
            )
        )
        topic_id = conn.execute(
            select(schema.topics.c.id).where(schema.topics.c.channel_id == channel_id)
        ).scalar_one()
        conn.execute(
            schema.videos.insert().values(
                id=video_id,
                channel_id=channel_id,
                topic_id=topic_id,
                state="publishing",
                form_key="test",
                lease_token=token,
                leased_by="test",
            )
        )
        conn.execute(
            schema.channel_credentials.insert().values(
                channel_id=channel_id,
                platform="youtube",
                ciphertext=b"test",
                nonce=b"test",
                key_version="v1",
                metadata={"account_id": "UC-CONCURRENT"},
                status="connected",
                scopes=[],
            )
        )
    return channel_id, video_id, WorkClaim(video_id, State.PUBLISHING, token, "test")


def test_two_connections_create_one_operation(postgres_engine):
    _, _, claim = _seed(postgres_engine)
    barrier = threading.Barrier(2)
    operation_ids = []

    def create():
        with postgres_engine.begin() as conn:
            barrier.wait(timeout=5)
            operation_ids.append(ensure_operation(conn, claim, "youtube").operation_id)

    threads = [threading.Thread(target=create) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert len(set(operation_ids)) == 1
    with postgres_engine.begin() as conn:
        assert len(conn.execute(select(schema.publications)).all()) == 1


def test_two_attempt_starters_create_one_active_attempt(postgres_engine):
    _, _, claim = _seed(postgres_engine)
    with postgres_engine.begin() as conn:
        operation = ensure_operation(conn, claim, "youtube")
    barrier = threading.Barrier(2)
    outcomes = []

    def start():
        try:
            with postgres_engine.begin() as conn:
                barrier.wait(timeout=5)
                outcomes.append(begin_attempt(conn, claim, operation.id, "new_upload"))
        except OperationConflict:
            outcomes.append("conflict")

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert len([result for result in outcomes if result != "conflict"]) == 1
    assert outcomes.count("conflict") == 1


def test_stale_lease_cannot_persist_session_or_mark_live(postgres_engine):
    _, video_id, claim = _seed(postgres_engine)
    with postgres_engine.begin() as conn:
        operation = ensure_operation(conn, claim, "youtube")
        attempt = begin_attempt(conn, claim, operation.id, "new_upload")
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(lease_token="replacement-token")
        )
    cipher = CredentialCipher({"v1": b"x" * 32}, "v1")

    with pytest.raises(LeaseLost):
        with postgres_engine.begin() as conn:
            store_session_uri(
                conn, claim, operation.id, attempt.id, "https://upload.test/secret", cipher
            )
    with pytest.raises(LeaseLost):
        with postgres_engine.begin() as conn:
            mark_live(
                conn,
                claim,
                operation.id,
                attempt.id,
                RemotePublication("yt-id", "https://youtube.test/yt-id"),
            )


def test_two_risk_retries_authorize_one_replacement(postgres_engine):
    _, _, claim = _seed(postgres_engine)
    with postgres_engine.begin() as conn:
        operation = ensure_operation(conn, claim, "youtube")
        conn.execute(
            schema.publications.update()
            .where(schema.publications.c.id == operation.id)
            .values(state="reconciliation_required")
        )
    barrier = threading.Barrier(2)
    outcomes = []

    def authorize():
        try:
            with postgres_engine.begin() as conn:
                barrier.wait(timeout=5)
                retry_with_risk(
                    conn,
                    operation.id,
                    confirmed_account_id="UC-CONCURRENT",
                    note="Concurrent operator authorization test.",
                )
            outcomes.append("authorized")
        except OperationConflict:
            outcomes.append("conflict")

    threads = [threading.Thread(target=authorize) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert sorted(outcomes) == ["authorized", "conflict"]
    with postgres_engine.begin() as conn:
        assert len(conn.execute(select(schema.publication_resolution_events)).all()) == 1
