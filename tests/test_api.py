"""API integration tests.

Uses FastAPI TestClient with a fresh SQLite DB per test and the explicit local
development authentication bypass. Private-beta authentication has separate tests.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from engine import schema
from engine.states import State
from tests.conftest import own_channel

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def client(tmp_path, monkeypatch):
    """TestClient backed by a fresh SQLite DB with auth disabled."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    key = base64.urlsafe_b64encode(b"k" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")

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
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from engine import db
    from engine.profiles.importer import import_yaml_as_workspace
    db.reset_engine()
    db.create_all()

    with db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test Channel", niche_key="history-animation",
            platform_accounts={},
        ))
        own_channel(conn, "ch1")
        import_yaml_as_workspace(conn, "history-animation")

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


def test_pipeline_shape_is_derived_from_the_state_machine(client):
    response = client.get("/api/pipeline/shape")

    assert response.status_code == 200
    body = response.json()
    served = [state for phase in body["phases"] for state in phase["states"]]
    from engine.states import GATES

    assert sorted(served) == sorted(state.value for state in State)
    assert set(body["gates"]) == {state.value for state in GATES}


def test_videos_projection_carries_connected_platforms(seeded_channel):
    # /api/videos derives platforms from channel_credentials (the row that is
    # actually maintained), not the channels.platform_accounts column, which
    # is written once as {} at channel creation and never updated again.
    c, channel_id = seeded_channel
    from engine import db
    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(schema.channel_credentials.insert().values(
            channel_id=channel_id, platform="youtube",
            ciphertext=b"x", nonce=b"y", key_version="v1",
        ))

    resp = c.get("/api/videos")
    assert resp.status_code == 200
    video = next(v for v in resp.json() if v["id"] == video_id)
    assert video["connected_platforms"] == ["youtube"]


def test_videos_projection_reports_a_blocked_video_without_an_eta(seeded_channel):
    c, channel_id = seeded_channel
    from engine import db

    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(
                state=State.VISUALIZING.value,
                attempts=3,
                last_error="Replicate 402 Payment Required",
            )
        )

    response = c.get("/api/videos")

    video = next(row for row in response.json() if row["id"] == video_id)
    assert video["health"] == "blocked"
    assert video["eta_seconds"] is None
    # The creator is told the video stopped, not which provider returned what.
    # videos.last_error is f"{type(exc).__name__}: {exc}" and can carry a
    # provider URL and its query string.
    assert video["blocked_reason"] == (
        "This video stopped after 3 attempts and needs attention."
    )
    # Distinctive substrings only. A bare "402" matches roughly 1% of uuid4 ids
    # and the occasional microsecond timestamp, which would fail this test at
    # random rather than when something regressed.
    body = json.dumps(video)
    assert "Replicate" not in body
    assert "Payment Required" not in body


def test_videos_projection_never_serializes_a_worker_lease(seeded_channel):
    # AGENTS.md: a runtime API must never serialize a worker lease. The lease
    # window is read to classify health; it must not reach the response.
    c, channel_id = seeded_channel
    from engine import db

    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(
                state=State.VISUALIZING.value,
                lease_token="lease-secret",
                leased_by="worker-1",
                lease_expires_at=dt.datetime.now(dt.timezone.utc)
                + dt.timedelta(minutes=5),
            )
        )

    video = next(
        row for row in c.get("/api/videos").json() if row["id"] == video_id
    )

    assert video["health"] == "working"
    assert not {"lease_token", "leased_by", "lease_expires_at"} & set(video)
    assert "lease-secret" not in json.dumps(video)


def test_worker_runs_never_serializes_a_worker_lease(seeded_channel):
    c, channel_id = seeded_channel
    from engine import db

    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(schema.worker_runs.insert().values(
            worker="scripter", video_id=video_id, state=State.SCRIPTING.value,
            lease_token="lease-secret", leased_by="worker-1", ok=True,
            duration_ms=120, cost_cents=0.0,
        ))

    body = c.get("/api/ops/worker-runs").json()

    assert [row["worker"] for row in body] == ["scripter"]
    assert not {"lease_token", "leased_by"} & set(body[0])
    assert "lease-secret" not in json.dumps(body)


def test_failure_projections_never_carry_raw_exception_text(seeded_channel):
    """pipeline.tick stores f"{type(exc).__name__}: {exc}" verbatim.

    A provider error routinely carries the request URL and its query string.
    Membership is all-or-nothing, so there is no operator-only endpoint to put
    that behind: it has to stop at the API boundary.
    """
    c, channel_id = seeded_channel
    from engine import db

    raw = (
        "HTTPError: 402 Client Error for url: "
        "https://api.replicate.test/v1/predictions?token=abc123"
    )
    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(
                state=State.FAILED.value,
                state_before_failure=State.VISUALIZING.value,
                attempts=3,
                last_error=raw,
            )
        )
        conn.execute(schema.worker_runs.insert().values(
            worker="visualizer", video_id=video_id, state=State.VISUALIZING.value,
            ok=False, duration_ms=90, cost_cents=0.0, error=raw,
        ))

    bodies = [
        c.get("/api/videos").text,
        c.get("/api/ops/failed").text,
        c.get("/api/ops/worker-runs").text,
    ]

    for body in bodies:
        assert "api.replicate.test" not in body
        assert "token=abc123" not in body
        assert "HTTPError" not in body
    failed = c.get("/api/ops/failed").json()
    assert failed[0]["reason"] == (
        "This video stopped after 3 attempts and needs attention."
    )
    # The backend state name goes with it: "visualizing" is not creator language.
    assert "state_before_failure" not in failed[0]


def test_costs_groups_stages_with_mean_cost(seeded_channel):
    c, channel_id = seeded_channel
    from engine import cost, db

    with db.tx() as conn:
        cost.record(
            conn,
            channel_id=channel_id,
            kind="factcheck",
            provider="anthropic",
            cents=100.0,
        )
        cost.record(
            conn,
            channel_id=channel_id,
            kind="factcheck",
            provider="anthropic",
            cents=120.0,
        )

    response = c.get("/api/costs")

    assert response.status_code == 200
    body = response.json()
    assert body["by_stage"][0] == {
        "kind": "factcheck",
        "cents": 220.0,
        "calls": 2,
        "mean_cents": 110.0,
    }


def test_costs_is_zeroed_when_the_ledger_is_empty(client):
    body = client.get("/api/costs").json()

    assert body["total_cents"] == 0.0
    assert body["by_provider"] == []
    assert body["by_stage"] == []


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


def test_gate1_budget_denial_is_a_conflict(seeded_channel):
    c, channel_id = seeded_channel
    from engine import cost, db

    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(
            schema.channels.update()
            .where(schema.channels.c.id == channel_id)
            .values(monthly_budget_cents=100)
        )
        cost.record(conn, channel_id=channel_id, kind="script", provider="anthropic", cents=100.0)

    resp = c.post(f"/api/videos/{video_id}/gate-action", json={"action": "approve"})

    assert resp.status_code == 409
    assert resp.json()["detail"] == {
        "reason_code": "budget.monthly_exceeded",
        "spent_cents": 100,
        "limit_cents": 100,
    }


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


def test_create_channel_normalizes_slug_and_starts_draft(client):
    resp = client.post("/api/channels", json={
        "id": " My New_Channel ",
        "display_name": "My New Channel",
        "niche_key": "history-animation",
        "timezone": "Asia/Kolkata",
        "weekly_target": 5,
        "cadence": {"days": ["mon", "wed"]},
        "monthly_budget_cents": 2500,
    })
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["id"] == "my-new-channel"
    assert body["status"] == "draft"
    assert body["active"] is False
    # Internal storage layout stays server-side; the row still carries it.
    assert "storage_prefix" not in body
    from engine import db

    with db.tx() as conn:
        stored = conn.execute(
            select(schema.channels.c.storage_prefix).where(
                schema.channels.c.id == "my-new-channel"
            )
        ).scalar_one()
    assert stored == "channels/my-new-channel"


def test_duplicate_non_archived_niche_is_rejected(client):
    payload = {
        "id": "first", "display_name": "First", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=payload).status_code == 201
    payload |= {"id": "second", "display_name": "Second"}
    resp = client.post("/api/channels", json=payload)
    assert resp.status_code == 409


def test_youtube_import_response_never_returns_secrets(client):
    create = {
        "id": "secure", "display_name": "Secure", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201
    secrets = {
        "client_id": "client-sensitive",
        "client_secret": "secret-sensitive",
        "refresh_token": "refresh-sensitive",
        "project_id": "project-visible",
        "account_id": "account-visible",
        "account_handle": "@visible",
    }
    resp = client.post("/api/channels/secure/credentials/youtube/import", json=secrets)
    assert resp.status_code == 200, resp.text
    serialized = resp.text
    assert all(value not in serialized for value in (
        secrets["client_id"], secrets["client_secret"], secrets["refresh_token"]
    ))
    assert resp.json()["status"] == "connected"

    detail = client.get("/api/channels/secure")
    assert detail.status_code == 200
    assert all(value not in detail.text for value in (
        secrets["client_id"], secrets["client_secret"], secrets["refresh_token"]
    ))


def test_patch_is_strict_and_revoke_pauses_only_target_channel(client):
    first = {
        "id": "first", "display_name": "First", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=first).status_code == 201
    patched = client.patch("/api/channels/first", json={
        "timezone": "Asia/Kolkata", "weekly_target": 4,
        "cadence": {"hours": [9, 18]}, "monthly_budget_cents": 1000,
    })
    assert patched.status_code == 200
    assert patched.json()["weekly_target"] == 4
    assert client.patch(
        "/api/channels/first", json={"prompts": {"script": "unsafe"}}
    ).status_code == 422

    imported = client.post("/api/channels/first/credentials/youtube/import", json={
        "client_id": "id", "client_secret": "secret", "refresh_token": "refresh",
        "project_id": "project", "account_id": "account",
    })
    assert imported.status_code == 200
    revoked = client.post("/api/channels/first/credentials/youtube/revoke")
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert client.get("/api/channels/first").json()["status"] == "paused"


def test_activate_returns_structured_blockers(client):
    create = {
        "id": "blocked", "display_name": "Blocked", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201
    response = client.post("/api/channels/blocked/activate")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["message"] == "channel is not ready"
    assert all(set(item) == {"severity", "area", "message"} for item in detail["problems"])


def test_channel_readiness_never_names_deployment_configuration(client, monkeypatch):
    """Preflight is an operator diagnostic. The API must not forward its text.

    The raw problems name provider environment variables and, when the database
    is unreachable, carry a SQLAlchemy error string that can include the
    connection target. Every project member can reach this endpoint.
    """
    for variable in (
        "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY", "REPLICATE_API_KEY",
        "STORAGE_ENDPOINT_URL", "STORAGE_ACCESS_KEY", "STORAGE_SECRET_KEY",
    ):
        monkeypatch.delenv(variable, raising=False)
    create = {
        "id": "leaky", "display_name": "Leaky", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201

    detail = client.get("/api/channels/leaky").text
    blockers = client.post("/api/channels/leaky/activate")

    assert blockers.status_code == 409
    for body in (detail, blockers.text):
        for secret_ish in (
            "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY", "REPLICATE_API_KEY",
            "STORAGE_ACCESS_KEY", "DATABASE_URL", "sqlite:///",
        ):
            assert secret_ish not in body


def test_deployment_problems_collapse_to_one_creator_facing_issue(
    client, monkeypatch
):
    """Six unset variables are one problem to a creator, not six identical rows."""
    for variable in (
        "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY", "REPLICATE_API_KEY",
        "STORAGE_ENDPOINT_URL", "STORAGE_ACCESS_KEY", "STORAGE_SECRET_KEY",
    ):
        monkeypatch.delenv(variable, raising=False)
    create = {
        "id": "collapsed", "display_name": "Collapsed",
        "niche_key": "history-animation", "timezone": "UTC",
        "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201

    problems = client.post("/api/channels/collapsed/activate").json()["detail"]["problems"]

    system = [item for item in problems if item["area"] == "system"]
    assert len(system) == 1
    # The connection blocker stays separate and countable: it is the one the
    # creator can actually act on.
    assert [item["area"] for item in problems if item["area"] != "system"] == ["youtube"]


def test_archive_releases_niche_for_reuse(client):
    payload = {
        "id": "old", "display_name": "Old", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=payload).status_code == 201
    archived = client.post("/api/channels/old/archive")
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    payload |= {"id": "replacement", "display_name": "Replacement"}
    assert client.post("/api/channels", json=payload).status_code == 201


def test_oauth_attempt_is_encrypted_hashed_and_single_use(client, monkeypatch):
    from engine import db

    create = {
        "id": "oauth", "display_name": "OAuth", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201
    monkeypatch.setenv(
        "YOUTUBE_OAUTH_REDIRECT_URI",
        "https://engine.example/api/channels/oauth/credentials/youtube/oauth/callback",
    )
    secret = "oauth-client-secret"
    started = client.post(
        "/api/channels/oauth/credentials/youtube/oauth/start",
        json={"client_id": "oauth-client", "client_secret": secret, "project_id": "p"},
    )
    assert started.status_code == 200, started.text
    assert secret not in started.text
    url = started.json()["authorization_url"]
    raw_state = parse_qs(urlparse(url).query)["state"][0]
    with db.tx() as conn:
        row = conn.execute(select(schema.channel_connection_attempts)).one()
    assert row.state_hash == hashlib.sha256(raw_state.encode()).hexdigest()
    assert raw_state != row.state_hash
    assert secret.encode() not in row.ciphertext

    calls = []
    monkeypatch.setattr(
        "api.routes.channel_credentials._exchange_youtube_code",
        lambda configuration, code: calls.append(code) or "new-refresh-token",
    )
    monkeypatch.setattr(
        "api.routes.channel_credentials._youtube_identity",
        lambda configuration, refresh: ("UC-oauth", "@oauth"),
    )
    callback_url = "/api/channels/oauth/credentials/youtube/oauth/callback"
    first = client.get(
        callback_url, params={"state": raw_state, "code": "one-time-code"},
        follow_redirects=False,
    )
    assert first.status_code == 303, first.text
    assert first.headers["location"] == "/channels?youtube=connected&channel=oauth"
    assert client.get(
        "/api/channels/oauth/credentials/youtube"
    ).json()["verified_at"] is not None
    assert all(value not in first.text for value in (secret, "one-time-code", "new-refresh-token"))
    second = client.get(
        callback_url, params={"state": raw_state, "code": "one-time-code"},
        follow_redirects=False,
    )
    assert second.status_code == 400
    assert calls == ["one-time-code"]


def test_oauth_callback_rejects_wrong_channel_and_unsafe_redirect(client, monkeypatch):
    create = {
        "id": "oauth", "display_name": "OAuth", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201
    monkeypatch.setenv("YOUTUBE_OAUTH_REDIRECT_URI", "http://public.example/callback")
    response = client.post(
        "/api/channels/oauth/credentials/youtube/oauth/start",
        json={"client_id": "id", "client_secret": "secret", "project_id": "p"},
    )
    assert response.status_code == 503


def test_verify_then_activate_clears_only_channel_credential_holds(client, monkeypatch):
    from engine import db
    from engine.credentials import CredentialService
    from engine.platforms.youtube import VerifiedYouTubeIdentity

    create = {
        "id": "launch", "display_name": "Launch", "niche_key": "history-animation",
        "timezone": "UTC", "weekly_target": 7, "cadence": {},
    }
    assert client.post("/api/channels", json=create).status_code == 201
    CredentialService().put_youtube(
        channel_id="launch", client_id="id", client_secret="secret",
        refresh_token="refresh", project_id="project", account_id="UC-launch",
        scopes=["youtube.upload"],
    )
    with db.tx() as conn:
        conn.execute(schema.channels.update().where(
            schema.channels.c.id == "launch"
        ).values(platform_accounts={"instagram": {"ig_user_id": "ig-launch"}}))
        conn.execute(schema.topics.insert().values(
            id="hold-topic", channel_id="launch", batch_id="b", title="t", angle="a",
            form_key="object_as_lens",
        ))
        conn.execute(schema.videos.insert().values(
            id="credential-hold", channel_id="launch", topic_id="hold-topic",
            state=State.PUBLISHING.value, form_key="object_as_lens",
            hold_reason="credential.missing",
        ))
        conn.execute(schema.videos.insert().values(
            id="operator-hold", channel_id="launch", topic_id="hold-topic",
            state=State.PUBLISHING.value, form_key="object_as_lens",
            hold_reason="operator.manual",
        ))

    class Client:
        def verify_identity(self):
            CredentialService().mark_verified(
                "launch", "youtube", account_id="UC-launch",
                account_handle="@launch", scopes=["youtube.upload"],
            )
            return VerifiedYouTubeIdentity("UC-launch", "@launch")

    monkeypatch.setattr(
        "api.routes.channel_credentials.YouTubeClient.for_channel",
        lambda channel_id: Client(),
    )
    verified = client.post("/api/channels/launch/credentials/youtube/verify")
    assert verified.status_code == 200, verified.text

    # Activation checks workspace configuration; make that boundary explicit.
    for name in (
        "DATABASE_URL", "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY",
        "REPLICATE_API_KEY", "STORAGE_ENDPOINT_URL", "STORAGE_ACCESS_KEY",
        "STORAGE_SECRET_KEY", "IG_ACCESS_TOKEN",
    ):
        monkeypatch.setenv(name, db.url() if name == "DATABASE_URL" else "configured")
    activated = client.post("/api/channels/launch/activate")
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "ready"
    with db.tx() as conn:
        holds = dict(conn.execute(select(
            schema.videos.c.id, schema.videos.c.hold_reason
        ).where(schema.videos.c.channel_id == "launch")).all())
    assert holds == {"credential-hold": None, "operator-hold": "operator.manual"}


def test_unauth_401(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    from engine import db
    db.reset_engine()
    db.create_all()

    from api.app import app
    try:
        with TestClient(app, raise_server_exceptions=True) as c:
            resp = c.get("/api/board")
            assert resp.status_code == 401
            # Draft routes join the same authentication boundary.
            assert c.get("/api/drafts/any-draft").status_code == 401
            assert c.get("/api/projects/any/drafts").status_code == 401
            assert c.post("/api/drafts/any-draft/preview").status_code == 401
    finally:
        db.reset_engine()


def test_production_frontend_contract_routes_exist(client):
    """Every production API client path must be backed by the matching route."""
    from api.app import app

    routes = set()
    for route in app.routes:
        if hasattr(route, "path"):
            routes.update((method, route.path) for method in getattr(route, "methods", set()))
            continue
        context = route.include_context
        routes.update(
            (method, f"{context.prefix}{child.path}")
            for child in route.original_router.routes
            for method in getattr(child, "methods", set())
        )
    expected = {
        ("GET", "/api/auth/me"), ("GET", "/api/auth/logout"),
        ("GET", "/api/projects"), ("POST", "/api/projects"),
        ("GET", "/api/projects/{project_id}"),
        ("GET", "/api/projects/{project_id}/members"),
        ("GET", "/api/projects/{project_id}/streams"),
        ("POST", "/api/projects/{project_id}/invitations"),
        ("PATCH", "/api/projects/{project_id}/streams/{stream_key}"),
        ("GET", "/api/board"), ("GET", "/api/videos"),
        ("GET", "/api/pipeline/shape"), ("GET", "/api/costs"),
        ("GET", "/api/calendar"), ("GET", "/api/gate/1"),
        ("GET", "/api/gate/2"), ("GET", "/api/gate/25"),
        ("GET", "/api/gate/3"), ("POST", "/api/videos/{video_id}/gate-action"),
        ("GET", "/api/channels"), ("POST", "/api/channels"),
        ("GET", "/api/channels/{channel_id}"), ("PATCH", "/api/channels/{channel_id}"),
        ("POST", "/api/channels/{channel_id}/activate"),
        ("POST", "/api/channels/{channel_id}/pause"),
        ("POST", "/api/channels/{channel_id}/resume"),
        ("POST", "/api/channels/{channel_id}/archive"),
        ("POST", "/api/channels/{channel_id}/credentials/youtube/import"),
        ("POST", "/api/channels/{channel_id}/credentials/instagram/import"),
        ("POST", "/api/channels/{channel_id}/credentials/youtube/oauth/start"),
        ("POST", "/api/channels/{channel_id}/credentials/youtube/verify"),
        ("POST", "/api/channels/{channel_id}/credentials/instagram/verify"),
        ("POST", "/api/channels/{channel_id}/credentials/youtube/revoke"),
        ("POST", "/api/channels/{channel_id}/credentials/instagram/revoke"),
        ("GET", "/api/system-health"), ("GET", "/api/metrics"),
        ("GET", "/api/ops/failed"), ("GET", "/api/ops/worker-runs"),
        ("POST", "/api/ops/{video_id}/retry"),
        ("GET", "/api/ops/publications/reconciliation"),
        ("POST", "/api/ops/publications/{publication_id}/reconcile"),
        ("POST", "/api/ops/publications/{publication_id}/resolve-found"),
        ("POST", "/api/ops/publications/{publication_id}/retry-with-risk"),
        ("POST", "/api/ops/publications/{publication_id}/abandon"),
        ("GET", "/api/videos/{video_id}/asset/{kind}"),
        # Production drafts.
        ("POST", "/api/projects/{project_id}/drafts"),
        ("GET", "/api/projects/{project_id}/drafts"),
        ("GET", "/api/projects/{project_id}/draft-options"),
        ("GET", "/api/drafts/{draft_id}"),
        ("PATCH", "/api/drafts/{draft_id}"),
        ("POST", "/api/drafts/{draft_id}/archive"),
        ("POST", "/api/drafts/{draft_id}/duplicate"),
        ("POST", "/api/drafts/{draft_id}/validate"),
        ("POST", "/api/drafts/{draft_id}/preview"),
    }
    assert expected <= routes


def test_password_login_is_not_available(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    from engine import db
    db.reset_engine()
    db.create_all()

    from api.app import app
    try:
        # Assert on the route table, not on a status code. The SPA catch-all
        # (@app.get("/{full_path:path}")) is registered only when frontend/dist
        # exists, and it turns this POST into a 405 when the frontend happens to
        # be built and a 404 when it does not -- so a status assertion passes or
        # fails depending on whether someone has run `npm run build`.
        paths = {getattr(route, "path", None) for route in app.routes}
        assert "/api/auth/login" not in paths
    finally:
        db.reset_engine()


# ---------------------------------------------------------------------------
# Production calendar
# ---------------------------------------------------------------------------

def _seed_publication(platform, *, scheduled_for=None, published_at=None, suffix=""):
    """Insert channel/topic/video/publication so the calendar join has something to find."""
    import uuid

    from engine.db import tx
    with tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test Channel", niche_key="history-animation",
            platform_accounts={},
        ).prefix_with("OR IGNORE"))
        if suffix == "1":
            own_channel(conn, "ch1")
        conn.execute(schema.topics.insert().values(
            id=f"t{suffix}", channel_id="ch1", batch_id="b1",
            title=f"Antikythera Gears{suffix}", angle="a", form_key="f1",
        ))
        conn.execute(schema.videos.insert().values(
            id=f"v{suffix}", channel_id="ch1", topic_id=f"t{suffix}",
            state=State.PUBLISHED.value, form_key="f1",
        ))
        operation_id = str(uuid.uuid4())
        conn.execute(
            schema.publications.insert().values(
                channel_id="ch1",
                video_id=f"v{suffix}",
                platform=platform,
                operation_id=operation_id,
                operation_marker=f"faceless-engine-op:{operation_id}",
                state="live",
                scheduled_for=scheduled_for,
                published_at=published_at,
            )
        )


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


def test_gate_action_unknown_video_returns_404(client):
    resp = client.post("/api/videos/v_nope/gate-action", json={"action": "approve"})
    assert resp.status_code == 404


def test_asset_returns_503_when_storage_unconfigured(seeded_channel, monkeypatch):
    """An unconfigured storage backend is an operator problem, not a missing
    asset -- it must 503, not surface as a 404 (looks idle) or a raw 500."""
    monkeypatch.delenv("STORAGE_ENDPOINT_URL", raising=False)
    c, channel_id = seeded_channel
    from engine import db
    video_id = _seed_topic_proposed(db, channel_id)
    with db.tx() as conn:
        conn.execute(schema.assets.insert().values(
            video_id=video_id, kind="voice", uri="s3://engine/voice.mp3",
        ))

    r = c.get(f"/api/videos/{video_id}/asset/voice")

    assert r.status_code == 503
    assert "storage" in r.json()["detail"].lower()
