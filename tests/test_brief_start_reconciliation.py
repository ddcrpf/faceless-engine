from __future__ import annotations

from sqlalchemy import func, select

from tests.brief_start_helpers import post_start, start_priced

pytest_plugins = ("tests.brief_start_fixtures",)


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


def test_uncommitted_outcome_remains_durably_bound_and_polls_202(
    priced_start_client, monkeypatch
):
    client, db, draft_id, _ = priced_start_client

    from sqlalchemy.exc import OperationalError

    from engine import schema
    from engine.briefs import start as start_module

    def lose_commit_outcome(transaction):
        raise OperationalError("commit", {}, RuntimeError("outcome unavailable"))

    monkeypatch.setattr(start_module, "_commit_materialization", lose_commit_outcome)
    first = post_start(client, draft_id, key="lost-response")
    same = post_start(client, draft_id, key="lost-response")
    conflict = post_start(client, draft_id, key="lost-response", maximum=2_001)
    different = post_start(client, draft_id, key="different-key")
    poll = client.get("/api/draft-starts/lost-response")
    assert first.status_code == same.status_code == different.status_code == poll.status_code == 202
    assert conflict.status_code == 409
    assert first.json()["outcome"] == same.json()["outcome"] == "checking_outcome"
    with db.tx() as conn:
        assert (
            conn.execute(select(func.count()).select_from(schema.draft_operations)).scalar_one()
            == 1
        )
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 0
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 0
        )
