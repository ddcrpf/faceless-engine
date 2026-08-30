from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import func, select

from tests.brief_start_helpers import post_start, start_priced

pytest_plugins = ("tests.brief_start_fixtures",)


def _crash_after_reservation(db, draft_id, monkeypatch, *, key: str) -> None:
    from engine.briefs import start as start_module

    original = start_module._materialize_start

    def crash(*args, **kwargs):
        raise RuntimeError("simulated process loss after reservation")

    monkeypatch.setattr(start_module, "_materialize_start", crash)
    with db.engine().connect() as conn, pytest.raises(RuntimeError):
        start_module.start_production(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            expected_revision=4,
            operation_key=key,
            maximum_cost_cents=2_000,
        )
    monkeypatch.setattr(start_module, "_materialize_start", original)


def _age_reservation(db, *, key: str) -> None:
    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.draft_operations.update()
            .where(schema.draft_operations.c.operation_key == key)
            .values(created_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=2))
        )


def test_same_key_replays_different_body_conflicts_and_later_key_returns_existing(
    priced_start_client,
):
    client, db, draft_id, _ = priced_start_client
    first = post_start(client, draft_id, key="start-one")
    replay = post_start(client, draft_id, key="start-one")
    conflict = post_start(client, draft_id, key="start-one", maximum=2_001)
    second = post_start(client, draft_id, key="start-two")

    assert first.status_code == replay.status_code == second.status_code == 201
    assert conflict.status_code == 409
    assert first.json()["video_id"] == replay.json()["video_id"] == second.json()["video_id"]
    from engine import schema

    with db.tx() as conn:
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 1
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 1
        )


def test_uncertain_operation_reconciles_to_committed_start(priced_start_client):
    client, db, draft_id, _ = priced_start_client
    started = start_priced(client, draft_id, key="start-uncertain")

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.draft_operations.update()
            .where(schema.draft_operations.c.operation_key == "start-uncertain")
            .values(state="uncertain", result=None)
        )

    response = client.get("/api/draft-starts/start-uncertain")
    assert response.status_code == 200
    assert response.json()["video_id"] == started["video_id"]
    with db.tx() as conn:
        operation = conn.execute(select(schema.draft_operations)).one()
    assert operation.state == "committed"


def test_start_service_owns_the_commit_boundary(priced_start_client):
    _, db, draft_id, _ = priced_start_client

    from engine.briefs.start import start_production

    with db.engine().connect() as conn:
        result = start_production(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            expected_revision=4,
            operation_key="service-commit",
            maximum_cost_cents=2_000,
        )

    from engine import schema

    with db.tx() as conn:
        assert result.video_id == conn.execute(select(schema.videos.c.id)).scalar_one()
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 1
        )


def test_lost_commit_response_returns_202_then_reconciles_without_duplicate(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client

    from sqlalchemy.exc import OperationalError

    from engine.briefs import start as start_module

    def commit_then_lose_response(transaction):
        transaction.commit()
        raise OperationalError("commit", {}, RuntimeError("response lost"))

    monkeypatch.setattr(start_module, "_commit_materialization", commit_then_lose_response)
    response = post_start(client, draft_id, key="lost-commit-response")
    assert response.status_code == 202
    assert response.json() == {
        "outcome": "checking_outcome",
        "status": "checking_outcome",
    }

    poll = client.get("/api/draft-starts/lost-commit-response")
    assert poll.status_code == 200
    retry = post_start(client, draft_id, key="lost-commit-response")
    assert retry.status_code == 201
    assert retry.json()["video_id"] == poll.json()["video_id"]
    from engine import schema

    with db.tx() as conn:
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 1
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 1
        )


def test_known_precommit_rollback_discards_reservation_and_allows_safe_retry(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client

    from sqlalchemy.exc import OperationalError

    from engine import schema
    from engine.briefs import start as start_module

    def lose_commit_outcome(transaction):
        raise OperationalError("commit", {}, RuntimeError("outcome unavailable"))

    original = start_module._commit_materialization
    monkeypatch.setattr(start_module, "_commit_materialization", lose_commit_outcome)
    first = post_start(client, draft_id, key="known-rollback")
    assert first.status_code == 409
    assert first.json()["detail"]["category"] == "try_again_safely"
    with db.tx() as conn:
        assert (
            conn.execute(select(func.count()).select_from(schema.draft_operations)).scalar_one()
            == 0
        )
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 0
    monkeypatch.setattr(start_module, "_commit_materialization", original)
    retry = post_start(client, draft_id, key="known-rollback")
    assert retry.status_code == 201


def test_binding_rollback_never_returns_an_unpollable_202(priced_start_client, monkeypatch):
    client, db, draft_id, _ = priced_start_client

    from sqlalchemy.exc import OperationalError

    from engine import schema
    from engine.briefs import start as start_module

    def rollback_then_lose_response(transaction):
        transaction.rollback()
        with transaction.connection.begin():
            transaction.connection.execute(schema.draft_operations.delete())
        raise OperationalError("commit", {}, RuntimeError("response unavailable"))

    original = start_module._commit_binding
    monkeypatch.setattr(start_module, "_commit_binding", rollback_then_lose_response)
    response = post_start(client, draft_id, key="binding-rollback")
    assert response.status_code == 409
    assert response.json()["detail"]["category"] == "try_again_safely"
    assert client.get("/api/draft-starts/binding-rollback").status_code == 404
    with db.tx() as conn:
        assert (
            conn.execute(select(func.count()).select_from(schema.draft_operations)).scalar_one()
            == 0
        )

    monkeypatch.setattr(start_module, "_commit_binding", original)
    assert post_start(client, draft_id, key="binding-rollback").status_code == 201


def test_old_crash_reservation_resumes_once_with_the_same_key(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client
    _crash_after_reservation(db, draft_id, monkeypatch, key="crashed-start")
    _age_reservation(db, key="crashed-start")

    resumed = post_start(client, draft_id, key="crashed-start")
    assert resumed.status_code == 201

    from engine import schema

    with db.tx() as conn:
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 1
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 1
        )


def test_old_crash_reservation_poll_terminates_and_same_key_can_retry(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client
    _crash_after_reservation(db, draft_id, monkeypatch, key="orphaned-start")
    _age_reservation(db, key="orphaned-start")

    poll = client.get("/api/draft-starts/orphaned-start")
    assert poll.status_code == 409
    assert poll.json()["detail"]["category"] == "try_again_safely"
    retry = post_start(client, draft_id, key="orphaned-start")
    assert retry.status_code == 201


def test_future_dated_crash_reservation_cannot_poll_forever(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client
    _crash_after_reservation(db, draft_id, monkeypatch, key="future-orphan")

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.draft_operations.update().values(
                created_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
            )
        )

    poll = client.get("/api/draft-starts/future-orphan")
    assert poll.status_code == 409
    assert poll.json()["detail"]["category"] == "try_again_safely"


def test_followup_key_conflicts_while_original_key_remains_pollable(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client
    _crash_after_reservation(db, draft_id, monkeypatch, key="original-start")

    second = post_start(client, draft_id, key="second-start")
    second_poll = client.get("/api/draft-starts/second-start")
    original_poll = client.get("/api/draft-starts/original-start")

    assert second.status_code == 409
    assert second.json()["detail"]["category"] == "start_conflict"
    assert second_poll.status_code == 404
    assert original_poll.status_code == 202


def test_followup_key_under_ambiguous_commit_resolves_to_the_started_production(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client
    started = start_priced(client, draft_id, key="first-key")

    from sqlalchemy.exc import OperationalError

    from engine import schema
    from engine.briefs import start as start_module

    def rollback_then_lose_response(transaction):
        transaction.rollback()
        with transaction.connection.begin():
            transaction.connection.execute(
                schema.draft_operations.delete().where(
                    schema.draft_operations.c.operation_key == "second-key"
                )
            )
        raise OperationalError("commit", {}, RuntimeError("response unavailable"))

    original = start_module._commit_binding
    monkeypatch.setattr(start_module, "_commit_binding", rollback_then_lose_response)
    followup = post_start(client, draft_id, key="second-key")
    monkeypatch.setattr(start_module, "_commit_binding", original)

    if followup.status_code == 202:
        poll = client.get("/api/draft-starts/second-key")
        assert poll.status_code != 404, "202 named a start key that cannot be polled"
    assert followup.status_code == 201
    assert followup.json()["video_id"] == started["video_id"]

    with db.tx() as conn:
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 1
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 1
        )
