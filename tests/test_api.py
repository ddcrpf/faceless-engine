"""API integration tests.

Uses FastAPI TestClient with a fresh SQLite DB per test. Auth is disabled by
default (DASHBOARD_PASSWORD not set). Tests that need auth explicitly monkeypatch
the env var.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from engine import schema
from engine.states import State

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    """TestClient backed by a fresh SQLite DB with auth disabled."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)

    # Reset the engine so it picks up the new DATABASE_URL.
    from engine import db
    db.reset_engine()
    db.create_all()

    # Import app AFTER env is set so it uses the right DB URL.
    from api.app import app
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c

    db.reset_engine()


@pytest.fixture()
def seeded_channel(tmp_path, monkeypatch):
    """Channel + DB, returns (client, channel_id)."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)

    from engine import db
    from engine import niche as niche_mod
    db.reset_engine()
    db.create_all()

    cfg = niche_mod.load("history-animation")
    niche_mod.snapshot(cfg)
    with db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test Channel", niche_key=cfg.key,
            platform_accounts={},
        ))

    from api.app import app
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c, "ch1"

    db.reset_engine()


def _seed_topic_proposed(db_mod, channel_id: str) -> str:
    """Insert a topic + video in TOPIC_PROPOSED state. Returns video id."""
    import uuid
    topic_id = str(uuid.uuid4())
    video_id = str(uuid.uuid4())
    with db_mod.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id=topic_id, channel_id=channel_id, batch_id="b1",
            title="Test Topic", angle="An interesting angle", why_now=None,
            form_key="object_as_lens", cost_cents=0.0,
        ))
        conn.execute(schema.videos.insert().values(
            id=video_id, channel_id=channel_id, topic_id=topic_id,
            state=State.TOPIC_PROPOSED.value, form_key="object_as_lens", cost_cents=0.0,
        ))
    return video_id


def _seed_scripting_video(db_mod, channel_id: str) -> str:
    """Insert a video in SCRIPTING state (not a gate state). Returns video id."""
    import uuid
    topic_id = str(uuid.uuid4())
    video_id = str(uuid.uuid4())
    with db_mod.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id=topic_id, channel_id=channel_id, batch_id="b2",
            title="Scripting Topic", angle="Angle", why_now=None,
            form_key="counterfactual", cost_cents=0.0,
        ))
        conn.execute(schema.videos.insert().values(
            id=video_id, channel_id=channel_id, topic_id=topic_id,
            state=State.SCRIPTING.value, form_key="counterfactual", cost_cents=0.0,
        ))
    return video_id


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_board_returns_counts(client):
    resp = client.get("/api/board")
    assert resp.status_code == 200
    body = resp.json()
    assert "counts" in body
    assert isinstance(body["counts"], dict)


def test_gate1_returns_topic_proposed(seeded_channel):
    c, channel_id = seeded_channel
    from engine import db
    video_id = _seed_topic_proposed(db, channel_id)

    resp = c.get("/api/gate/1")
    assert resp.status_code == 200
    ids = [v["id"] for v in resp.json()]
    assert video_id in ids


def test_gate_action_approve_topic(seeded_channel):
    c, channel_id = seeded_channel
    from engine import db
    video_id = _seed_topic_proposed(db, channel_id)

    resp = c.post(f"/api/videos/{video_id}/gate-action", json={"action": "approve"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["new_state"] == State.TOPIC_APPROVED.value

    # Confirm DB was updated.
    with db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.TOPIC_APPROVED.value


def test_gate_action_wrong_state_400(seeded_channel):
    c, channel_id = seeded_channel
    from engine import db
    video_id = _seed_scripting_video(db, channel_id)

    # SCRIPTING is not a gate state, so "approve" should fail with 400.
    resp = c.post(f"/api/videos/{video_id}/gate-action", json={"action": "approve"})
    assert resp.status_code == 400


def test_channels_returns_list(seeded_channel):
    c, channel_id = seeded_channel
    resp = c.get("/api/channels")
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, list)
    assert any(ch["id"] == channel_id for ch in body)


def test_unauth_401(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "secret")

    from engine import db
    db.reset_engine()
    db.create_all()

    from api.app import app
    try:
        with TestClient(app, raise_server_exceptions=True) as c:
            resp = c.get("/api/board")
            assert resp.status_code == 401
    finally:
        db.reset_engine()
        monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)


def test_login_sets_cookie(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "secret")
    # Required now: signing with the published default is refused, because
    # anyone reading this repo could forge a session cookie.
    monkeypatch.setenv("SECRET_KEY", "test-secret-not-the-default")

    from engine import db
    db.reset_engine()
    db.create_all()

    from api.app import app
    try:
        with TestClient(app, raise_server_exceptions=True) as c:
            resp = c.post("/api/auth/login", json={"password": "secret"})
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}
            assert "engine_session" in resp.cookies
    finally:
        db.reset_engine()
        monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)


# ---------------------------------------------------------------------------
# Production calendar
# ---------------------------------------------------------------------------

def _seed_publication(platform, *, scheduled_for=None, published_at=None, suffix=""):
    """Insert channel/topic/video/publication so the calendar join has something to find."""
    from engine.db import tx
    with tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test Channel", niche_key="history-animation",
            platform_accounts={},
        ).prefix_with("OR IGNORE"))
        conn.execute(schema.topics.insert().values(
            id=f"t{suffix}", channel_id="ch1", batch_id="b1",
            title=f"Antikythera Gears{suffix}", angle="a", form_key="f1",
        ))
        conn.execute(schema.videos.insert().values(
            id=f"v{suffix}", channel_id="ch1", topic_id=f"t{suffix}",
            state=State.PUBLISHED.value, form_key="f1",
        ))
        conn.execute(schema.publications.insert().values(
            video_id=f"v{suffix}", platform=platform, state="live",
            scheduled_for=scheduled_for, published_at=published_at,
        ))


def test_calendar_returns_scheduled_and_published_events(client):
    import datetime as dt
    _seed_publication("youtube", scheduled_for=dt.datetime(2026, 3, 4, 9, 0), suffix="1")
    _seed_publication("instagram", published_at=dt.datetime(2026, 3, 11, 18, 30), suffix="2")

    body = client.get("/api/calendar?month=2026-03").json()

    assert body["month"] == "2026-03"
    assert [(e["date"], e["kind"], e["platform"]) for e in body["events"]] == [
        ("2026-03-04", "scheduled", "youtube"),
        ("2026-03-11", "published", "instagram"),
    ]
    assert body["events"][0]["channel_name"] == "Test Channel"
    assert body["events"][0]["title"].startswith("Antikythera Gears")


def test_calendar_excludes_other_months(client):
    import datetime as dt
    _seed_publication("youtube", scheduled_for=dt.datetime(2026, 3, 4), suffix="1")

    assert client.get("/api/calendar?month=2026-04").json()["events"] == []
    assert client.get("/api/calendar?month=2026-02").json()["events"] == []


def test_calendar_published_wins_over_scheduled(client):
    """A publication that slipped shows the day it actually went out."""
    import datetime as dt
    _seed_publication(
        "youtube",
        scheduled_for=dt.datetime(2026, 3, 4),
        published_at=dt.datetime(2026, 3, 6),
        suffix="1",
    )

    events = client.get("/api/calendar?month=2026-03").json()["events"]
    assert [(e["date"], e["kind"]) for e in events] == [("2026-03-06", "published")]


def test_calendar_rejects_malformed_month(client):
    assert client.get("/api/calendar?month=nonsense").status_code == 422
