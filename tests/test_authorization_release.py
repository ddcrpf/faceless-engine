"""Authorizing more money for one held production, and actually releasing it.

The subtle part is that a video can be held by two different ceilings at once.
`authorize_stage` compares the projected spend against the creator's captured
maximum and, independently, against the single-video anomaly pause. Raising the
maximum alone therefore changes nothing for a video the anomaly stopped: the
next tick re-holds it on the ceiling that was never touched.

The first test here is the proof of that, driven through the real tick loop.
The rest are the contract: compare-and-set against a known current value, an
increase only, an append-only audit record of who changed what, and no effect
on the ceilings this decision does not cover.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.brief_production_helpers import spend, state_of, video_row

pytest_plugins = (
    "tests.brief_start_fixtures",
    "tests.brief_production_fixtures",
)


def drive(db, *, ticks=1):
    from engine import pipeline
    from engine.renderers import ken_burns  # noqa: F401
    from engine.workers import (  # noqa: F401
        factcheck,
        rendering,
        script,
        visualizing,
        voicing,
    )

    for _ in range(ticks):
        pipeline.tick(limit=1, ticker_id="task9.5")


@pytest.fixture()
def held_by_the_anomaly_pause(started_production, paid_transports, monkeypatch):
    """One real production stopped by the anomaly pause, not by its maximum.

    The pause is moved to a figure the fixture's spend can cross, so the case
    is about the pause rather than about the size of the constant.
    """
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, channel_id = started_production
    monkeypatch.setattr(authz, "single_video_anomaly_cents", lambda: 100)
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(authorized_cost_cents=900)
        )
    spend(db, channel_id=channel_id, video_id=video_id, cents=150)

    drive(db, ticks=2)
    row = video_row(db, video_id)
    assert row.hold_reason == authz.ANOMALY_PAUSE, row.hold_reason
    return db, video_id, channel_id


@pytest.fixture()
def release_client(held_by_the_anomaly_pause, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from fastapi.testclient import TestClient

    from api.app import app

    db, video_id, channel_id = held_by_the_anomaly_pause
    with TestClient(app) as client:
        yield client, db, video_id, channel_id


def _adjust(client, video_id, *, current, new):
    return client.post(
        f"/api/productions/{video_id}/authorization",
        json={"current_maximum_cents": current, "new_maximum_cents": new},
    )


# ---------------------------------------------------------------------------
# The ceiling that is easy to miss
# ---------------------------------------------------------------------------


def test_raising_the_maximum_alone_leaves_the_anomaly_pause_holding(
    held_by_the_anomaly_pause, paid_transports
):
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, _ = held_by_the_anomaly_pause
    paid_transports.clear()
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(authorized_cost_cents=2_000, hold_reason=None, held_at=None)
        )

    drive(db, ticks=2)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.ANOMALY_PAUSE
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_releasing_clears_both_ceilings_and_the_production_continues(
    release_client, paid_transports
):
    client, db, video_id, _ = release_client
    before = state_of(db, video_id)
    paid_transports.clear()

    response = _adjust(client, video_id, current=900, new=2_000)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["maximum_cents"] == 2_000
    assert body["previous_maximum_cents"] == 900
    assert body["single_video_pause_released"] is True
    assert body["hold_cleared"] is True
    assert video_row(db, video_id).hold_reason is None

    drive(db, ticks=2)

    assert video_row(db, video_id).hold_reason is None
    assert ("provider", "language") in paid_transports or state_of(db, video_id) != before


def test_a_released_video_is_still_stopped_by_the_new_maximum(release_client):
    client, db, video_id, channel_id = release_client
    _adjust(client, video_id, current=900, new=2_000)

    spend(db, channel_id=channel_id, video_id=video_id, cents=2_000)
    drive(db, ticks=2)

    from engine import production_authorization as authz

    assert video_row(db, video_id).hold_reason == authz.AUTHORIZATION_REQUIRED


# ---------------------------------------------------------------------------
# Compare and set
# ---------------------------------------------------------------------------


def test_a_stale_current_value_is_refused_and_reports_the_real_one(release_client):
    client, db, video_id, _ = release_client

    response = _adjust(client, video_id, current=500, new=2_000)

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["category"] == "authorization_changed"
    assert detail["maximum_cents"] == 900
    assert video_row(db, video_id).authorized_cost_cents == 900


def test_a_replayed_release_does_not_raise_the_maximum_twice(release_client):
    client, db, video_id, _ = release_client

    first = _adjust(client, video_id, current=900, new=2_000)
    replay = _adjust(client, video_id, current=900, new=2_000)

    assert first.status_code == 200
    assert replay.status_code == 409
    assert video_row(db, video_id).authorized_cost_cents == 2_000


@pytest.mark.parametrize("new", [900, 400, 0])
def test_only_an_increase_is_accepted(release_client, new):
    client, db, video_id, _ = release_client

    response = _adjust(client, video_id, current=900, new=new)

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["category"] == "adjust_cost"
    assert video_row(db, video_id).authorized_cost_cents == 900


# ---------------------------------------------------------------------------
# Evidence and scope
# ---------------------------------------------------------------------------


def test_the_decision_is_recorded_as_an_append_only_event(release_client):
    from engine import schema

    client, db, video_id, _ = release_client
    _adjust(client, video_id, current=900, new=2_000)

    with db.tx() as conn:
        rows = conn.execute(
            select(schema.audit_events).where(
                schema.audit_events.c.target_id == video_id
            )
        ).all()

    events = [row for row in rows if row.kind == "production.authorization_adjusted"]
    assert len(events) == 1
    event = events[0]
    assert event.actor_user_id == "dev-user"
    assert event.project_id == "project-1"
    assert event.target_type == "video"
    assert event.detail["previous_maximum_cents"] == 900
    assert event.detail["new_maximum_cents"] == 2_000
    assert event.detail["single_video_pause_released_cents"] == 2_000


def test_a_release_does_not_clear_an_exhausted_campaign_hold(release_client):
    from engine import production_authorization as authz
    from engine import schema

    client, db, video_id, _ = release_client
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(hold_reason=authz.CAMPAIGN_EXHAUSTED)
        )

    response = _adjust(client, video_id, current=900, new=2_000)

    assert response.status_code == 200, response.text
    assert response.json()["hold_cleared"] is False
    assert video_row(db, video_id).hold_reason == authz.CAMPAIGN_EXHAUSTED


def test_a_non_member_cannot_adjust_or_discover_the_production(release_client, monkeypatch):
    from api import auth
    from engine.authentication import CurrentUser

    client, db, video_id, _ = release_client
    monkeypatch.setattr(
        auth, "dev_current_user",
        lambda: CurrentUser(id="outsider", email="out@example.com", display_name=None),
    )

    response = _adjust(client, video_id, current=900, new=2_000)

    assert response.status_code == 404
    assert video_row(db, video_id).authorized_cost_cents == 900


def test_the_production_states_that_it_is_held_for_authorization(release_client):
    client, _db, video_id, _ = release_client

    body = client.get(f"/api/productions/{video_id}").json()

    assert body["authorization"]["held"] is True
    assert body["authorization"]["hold_kind"] == "single_video_pause"
    assert body["authorization"]["maximum_cents"] == 900
    assert "budget." not in client.get(f"/api/productions/{video_id}").text


def test_a_running_production_offers_no_authorization_hold(release_client):
    client, db, video_id, _ = release_client
    _adjust(client, video_id, current=900, new=2_000)

    body = client.get(f"/api/productions/{video_id}").json()

    assert body["authorization"]["held"] is False
    assert body["authorization"]["hold_kind"] is None
    assert body["authorization"]["maximum_cents"] == 2_000
