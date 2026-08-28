"""Cross-project isolation. A non-member must not read, mutate, or count another
project's channels, videos, assets, spend, or publications."""

from __future__ import annotations

import base64
import json
import os
import secrets

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import select

from engine import schema

_SESSION_SALT = "private-beta-session:v1"


def _seed_project(conn, *, suffix: str, user_id: str, state: str = "topic_proposed") -> None:
    """One user, one project, one bridged channel, one video, one publication."""
    conn.execute(schema.users.insert().values(
        id=user_id, email=f"{user_id}@example.com", display_name=user_id,
    ))
    conn.execute(schema.projects.insert().values(
        id=f"project-{suffix}", display_name=f"Project {suffix.upper()}",
        platform="youtube", timezone="UTC", status="active",
    ))
    conn.execute(schema.project_members.insert().values(
        id=f"member-{suffix}", project_id=f"project-{suffix}", user_id=user_id,
    ))
    conn.execute(schema.project_streams.insert().values(
        id=f"stream-{suffix}-short", project_id=f"project-{suffix}",
        key="youtube_short", enabled=True, settings={},
    ))
    conn.execute(schema.project_streams.insert().values(
        id=f"stream-{suffix}-long", project_id=f"project-{suffix}",
        key="youtube_longform", enabled=False, settings={},
    ))
    conn.execute(schema.channels.insert().values(
        id=f"channel-{suffix}", display_name=f"Channel {suffix.upper()}",
        niche_key="history-animation", platform_accounts={}, status="ready",
        project_id=f"project-{suffix}",
    ))
    conn.execute(schema.topics.insert().values(
        id=f"topic-{suffix}", channel_id=f"channel-{suffix}", batch_id="batch",
        title=f"Secret title {suffix}", angle="angle", form_key="object_as_lens",
    ))
    conn.execute(schema.videos.insert().values(
        id=f"video-{suffix}", channel_id=f"channel-{suffix}", topic_id=f"topic-{suffix}",
        state=state, form_key="object_as_lens",
    ))
    conn.execute(schema.assets.insert().values(
        video_id=f"video-{suffix}", kind="render", uri=f"r2://bucket/{suffix}.mp4",
    ))
    conn.execute(schema.cost_events.insert().values(
        channel_id=f"channel-{suffix}", video_id=f"video-{suffix}", kind="script",
        provider="anthropic", cents=25.0,
    ))
    conn.execute(schema.worker_runs.insert().values(
        worker="scripting", video_id=f"video-{suffix}", state="scripting", ok=True,
        duration_ms=1000,
    ))
    conn.execute(schema.publications.insert().values(
        channel_id=f"channel-{suffix}", video_id=f"video-{suffix}", platform="youtube",
        operation_id=f"op-{suffix}", operation_marker=f"faceless-engine-op:op-{suffix}",
        state="reconciliation_required", ambiguity_code="unknown",
    ))


@pytest.fixture()
def two_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'access.db'}")
    monkeypatch.setenv("AUTH_MODE", "private_beta")
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("SECRET_KEY", secrets.token_urlsafe(32))
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://testserver/api/auth/google/callback")
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")

    from engine import db

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        _seed_project(conn, suffix="a", user_id="user-a")
        _seed_project(conn, suffix="b", user_id="user-b")

    from api.app import app

    def _client(user_id: str) -> TestClient:
        client = TestClient(app, raise_server_exceptions=True)
        signer = TimestampSigner(os.environ["SECRET_KEY"], salt=_SESSION_SALT)
        client.cookies.set("engine_session", signer.sign(user_id).decode())
        return client

    yield _client
    db.reset_engine()


@pytest.fixture()
def client_a(two_projects) -> TestClient:
    return two_projects("user-a")


def test_unauthenticated_requests_are_rejected(two_projects):
    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as anonymous:
        assert anonymous.get("/api/projects").status_code == 401
        assert anonymous.get("/api/channels").status_code == 401


def test_project_list_only_returns_current_users_memberships(two_projects):
    assert [p["id"] for p in two_projects("user-a").get("/api/projects").json()] == ["project-a"]
    assert [p["id"] for p in two_projects("user-b").get("/api/projects").json()] == ["project-b"]


def test_project_list_reads_existing_safe_credential_identity_before_projection(client_a):
    from engine import db

    with db.tx() as conn:
        conn.execute(schema.channel_credentials.insert().values(
            channel_id="channel-a",
            platform="youtube",
            ciphertext=b"sealed",
            nonce=b"nonce",
            key_version="v1",
            metadata={"account_id": "UCconnected", "account_handle": "Connected Channel"},
            status="connected",
            scopes=["youtube.upload"],
        ))

    project = client_a.get("/api/projects").json()[0]

    assert project["connection"] == {
        "platform": "youtube",
        "status": "connected",
        "account_id": "UCconnected",
        "account_handle": "Connected Channel",
        "verified_at": None,
        "expires_at": None,
    }
    assert "ciphertext" not in client_a.get("/api/projects").text


def test_me_reports_the_session_user(client_a):
    assert client_a.get("/api/me").json()["id"] == "user-a"


def test_system_health_only_reports_the_current_members_latest_worker_activity(client_a):
    response = client_a.get("/api/system-health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["api"]["status"] == "healthy"
    assert body["database"]["status"] == "healthy"
    assert body["latest_worker_activity"] == {
        "worker": "scripting",
        "state": "scripting",
        "ok": True,
        "started_at": body["latest_worker_activity"]["started_at"],
    }
    assert "user-b" not in response.text


def test_other_project_is_404_and_leaks_no_detail(client_a):
    for path in ("/api/projects/project-b", "/api/projects/project-b/members",
                 "/api/projects/project-b/streams", "/api/channels/channel-b"):
        response = client_a.get(path)
        assert response.status_code == 404, path
        assert "Project B" not in response.text, path
        assert "Channel B" not in response.text, path


def test_other_project_video_actions_are_404(client_a):
    assert client_a.get("/api/videos/video-b/asset/render").status_code == 404
    assert client_a.post(
        "/api/videos/video-b/gate-action", json={"action": "approve"}
    ).status_code == 404
    assert client_a.post("/api/ops/video-b/retry").status_code == 404
    assert client_a.get("/api/channels/channel-b/credentials/youtube").status_code == 404


def test_other_project_publication_operations_are_404(client_a):
    from engine import db

    with db.tx() as conn:
        publication_id = conn.execute(
            select(schema.publications.c.id).where(
                schema.publications.c.channel_id == "channel-b"
            )
        ).scalar_one()

    assert client_a.post(
        f"/api/ops/publications/{publication_id}/abandon", json={"note": "not mine"}
    ).status_code == 404
    assert client_a.post(
        f"/api/ops/publications/{publication_id}/reconcile"
    ).status_code == 404


def test_list_endpoints_only_show_the_members_project(client_a):
    assert [v["id"] for v in client_a.get("/api/videos").json()] == ["video-a"]
    assert [c["id"] for c in client_a.get("/api/channels").json()] == ["channel-a"]
    assert [g["id"] for g in client_a.get("/api/gate/1").json()] == ["video-a"]
    assert [r["id"] for r in client_a.get("/api/ops/failed").json()] == []
    assert [r["video_id"] for r in client_a.get("/api/ops/worker-runs").json()] == ["video-a"]
    queue = client_a.get("/api/ops/publications/reconciliation").json()
    assert [row["channel_id"] for row in queue] == ["channel-a"]


def test_aggregates_never_count_another_project(client_a):
    board = client_a.get("/api/board").json()["counts"]
    costs = client_a.get("/api/costs").json()

    assert board["topic_proposed"] == 1
    assert costs["total_cents"] == 25.0
    assert [row["channel_id"] for row in costs["by_channel"]] == ["channel-a"]
    assert "Secret title b" not in client_a.get("/api/costs").text


def test_member_can_invite_and_toggle_a_producible_stream(client_a):
    invitation = client_a.post(
        "/api/projects/project-a/invitations", json={"email": "SISTER@example.com"}
    )
    assert invitation.status_code == 201
    assert invitation.json()["email"] == "sister@example.com"

    response = client_a.patch(
        "/api/projects/project-a/streams/youtube_short", json={"enabled": True}
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert response.json()["available"] is True


def test_a_stream_with_no_production_path_cannot_be_turned_on(client_a):
    """Publishing ignores the stream key and uses enabled_platforms[0].

    Long-form has no production path, so enabling it would promise a
    destination that never receives anything.
    """
    response = client_a.patch(
        "/api/projects/project-a/streams/youtube_longform", json={"enabled": True}
    )

    assert response.status_code == 422
    streams = client_a.get("/api/projects/project-a/streams").json()
    longform = next(s for s in streams if s["key"] == "youtube_longform")
    assert longform == {**longform, "enabled": False, "available": False}


def test_non_member_cannot_invite_into_another_project(client_a):
    response = client_a.post(
        "/api/projects/project-b/invitations", json={"email": "sister@example.com"}
    )
    assert response.status_code == 404
    from engine import db

    with db.tx() as conn:
        assert conn.execute(select(schema.project_invitations)).all() == []


def test_created_project_and_channel_are_never_ownerless(client_a):
    project = client_a.post("/api/projects", json={
        "display_name": "New Shorts", "platform": "youtube", "timezone": "UTC",
    })
    assert project.status_code == 201

    channel = client_a.post("/api/channels", json={
        "id": "science-en", "display_name": "Science EN", "niche_key": "science-discovery",
    })
    assert channel.status_code == 201

    from engine import db

    with db.tx() as conn:
        project_id = conn.execute(
            select(schema.channels.c.project_id).where(schema.channels.c.id == "science-en")
        ).scalar_one()
        members = conn.execute(
            select(schema.project_members.c.user_id).where(
                schema.project_members.c.project_id == project_id
            )
        ).scalars().all()
    assert project_id is not None
    assert members == ["user-a"]
    assert "science-en" in [c["id"] for c in client_a.get("/api/channels").json()]
    assert "science-en" not in [c["id"] for c in two_projects_client_b_channels(client_a)]


def two_projects_client_b_channels(client_a) -> list:
    """user-b's view, built from the same app instance as client_a."""
    from api.app import app

    client_b = TestClient(app, raise_server_exceptions=True)
    signer = TimestampSigner(os.environ["SECRET_KEY"], salt=_SESSION_SALT)
    client_b.cookies.set("engine_session", signer.sign("user-b").decode())
    return client_b.get("/api/channels").json()
