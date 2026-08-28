import base64
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'channels.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    key = base64.urlsafe_b64encode(b"c" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    from engine import db

    db.reset_engine()
    db.create_all()
    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as test_client:
        yield test_client
    db.reset_engine()


def _channel_payload(**overrides):
    payload = {
        "id": "history-en",
        "display_name": "History EN",
        "niche_key": "history-animation",
    }
    payload.update(overrides)
    return payload


def test_new_channel_defaults_to_youtube_only(client):
    response = client.post("/api/channels", json=_channel_payload())

    assert response.status_code == 201
    assert response.json()["enabled_platforms"] == ["youtube"]


def test_channel_accepts_instagram_now_that_the_adapter_exists(client):
    """The gate named its own exit condition: a channel-scoped credential and a
    publication-operation adapter. Both now exist, so the block is lifted."""
    response = client.post(
        "/api/channels",
        json=_channel_payload(enabled_platforms=["youtube", "instagram"]),
    )

    assert response.status_code == 201
    assert response.json()["enabled_platforms"] == ["youtube", "instagram"]


def test_channel_still_rejects_a_platform_with_no_adapter(client):
    """Lifting one gate must not open the door to every platform."""
    response = client.post(
        "/api/channels",
        json=_channel_payload(enabled_platforms=["youtube", "tiktok"]),
    )

    assert response.status_code == 422
    assert "not declared by niche" in response.json()["detail"]


def test_channel_rejects_platform_not_declared_by_niche(client):
    response = client.post(
        "/api/channels",
        json=_channel_payload(enabled_platforms=["tiktok"]),
    )

    assert response.status_code == 422
    assert "not declared by niche" in response.json()["detail"]


def test_channel_rejects_duplicate_enabled_platform(client):
    response = client.post(
        "/api/channels",
        json=_channel_payload(enabled_platforms=["youtube", "youtube"]),
    )

    assert response.status_code == 422
    assert "must not contain duplicates" in response.json()["detail"]


def test_channel_rejects_null_enabled_platform_update(client):
    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201

    response = client.patch(
        "/api/channels/history-en", json={"enabled_platforms": None}
    )

    assert response.status_code == 422
    assert "must be a list" in response.json()["detail"]


def test_channel_detail_without_credential_keys(client, monkeypatch):
    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201

    monkeypatch.delenv("CREDENTIAL_KEYS_JSON", raising=False)
    monkeypatch.delenv("CREDENTIAL_ACTIVE_KEY_VERSION", raising=False)

    response = client.get("/api/channels/history-en")

    assert response.status_code == 200
    assert response.json()["credentials"] == {"available": False}


def _import_youtube_credential(client, channel_id):
    return client.post(
        f"/api/channels/{channel_id}/credentials/youtube/import",
        json={
            "client_id": "client-id",
            "client_secret": "client-secret",
            "refresh_token": "refresh-token",
            "project_id": "project-1",
            "account_id": "UC123",
        },
    )


def test_connected_platforms_reflects_credentials(client):
    # channel_credentials.status defaults to "connected", not "active" -- a
    # filter on status == "active" would match nothing here and silently
    # reproduce the zero-forever bug. This seeds a row without overriding
    # status, so the assertion only passes if the derivation ignores the
    # status vocabulary and keys off revoked_at instead.
    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201
    assert created.json()["connected_platforms"] == []

    imported = _import_youtube_credential(client, "history-en")
    assert imported.status_code == 200

    listed = client.get("/api/channels")
    assert listed.status_code == 200
    channel = next(c for c in listed.json() if c["id"] == "history-en")
    assert channel["connected_platforms"] == ["youtube"]


def test_revoked_credential_is_not_a_connected_platform(client):
    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201
    imported = _import_youtube_credential(client, "history-en")
    assert imported.status_code == 200

    revoked = client.post("/api/channels/history-en/credentials/youtube/revoke")
    assert revoked.status_code == 200

    listed = client.get("/api/channels")
    channel = next(c for c in listed.json() if c["id"] == "history-en")
    assert channel["connected_platforms"] == []


def test_unreadable_credentials_are_not_mistaken_for_absent_credentials(client, monkeypatch):
    # niche_key is exclusive to one non-archived channel, so both cases below
    # share a single channel rather than creating a second one.
    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201

    # Case (a): channel with no credential row at all, keys present.
    absent = client.get("/api/channels/history-en")
    assert absent.status_code == 200

    # Case (b): channel WITH a credential row, but keys unset at read time.
    imported = _import_youtube_credential(client, "history-en")
    assert imported.status_code == 200

    monkeypatch.delenv("CREDENTIAL_KEYS_JSON", raising=False)
    monkeypatch.delenv("CREDENTIAL_ACTIVE_KEY_VERSION", raising=False)
    unreadable = client.get("/api/channels/history-en")
    assert unreadable.status_code == 200

    # The two situations are meaningfully different -- a working credential
    # this deployment cannot decrypt vs. no credential ever configured -- so
    # their response bodies must not collapse to the same shape.
    assert absent.json()["credentials"] != unreadable.json()["credentials"]
    assert absent.json()["credentials"] == {"youtube": None}
    assert unreadable.json()["credentials"] == {"available": False}


def test_created_channel_is_bridged_to_a_project_owned_by_the_creator(client):
    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201

    projects = client.get("/api/projects").json()
    assert [project["display_name"] for project in projects] == ["History EN"]

    detail = client.get(f"/api/projects/{projects[0]['id']}").json()
    assert detail["platform"] == "youtube"
    assert {stream["key"] for stream in detail["streams"]} == {
        "youtube_short", "youtube_longform"
    }


def test_instagram_channel_projects_expose_a_safe_connection_summary(client):
    created = client.post(
        "/api/channels",
        json=_channel_payload(id="history-instagram", enabled_platforms=["instagram"]),
    )

    assert created.status_code == 201
    project_id = created.json()["project_id"]

    imported = client.post(
        "/api/channels/history-instagram/credentials/instagram/import",
        json={
            "access_token": "instagram-token",
            "account_id": "17841400000000000",
            "account_handle": "history.animated",
            "expires_at": "2026-10-01T00:00:00Z",
        },
    )
    assert imported.status_code == 200

    project = next(
        item for item in client.get("/api/projects").json() if item["id"] == project_id
    )
    assert project["platform"] == "instagram"
    assert project["connection"] == {
        "platform": "instagram",
        "status": "connected",
        "account_id": "17841400000000000",
        "account_handle": "history.animated",
        "verified_at": None,
        "expires_at": "2026-10-01T00:00:00",
    }
    assert "instagram-token" not in str(project)

    detail = client.get(f"/api/projects/{project_id}")
    assert detail.status_code == 200
    assert detail.json()["connection"] == project["connection"]


def test_revoking_instagram_updates_the_project_connection_and_channel_status(client):
    created = client.post(
        "/api/channels",
        json=_channel_payload(id="history-instagram", enabled_platforms=["instagram"]),
    )
    assert created.status_code == 201
    imported = client.post(
        "/api/channels/history-instagram/credentials/instagram/import",
        json={
            "access_token": "instagram-token",
            "account_id": "17841400000000000",
            "expires_at": "2026-10-01T00:00:00Z",
        },
    )
    assert imported.status_code == 200

    revoked = client.post("/api/channels/history-instagram/credentials/instagram/revoke")

    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    project = next(
        item for item in client.get("/api/projects").json()
        if item["id"] == created.json()["project_id"]
    )
    assert project["connection"]["status"] == "revoked"
    assert client.get("/api/channels/history-instagram").json()["status"] == "paused"


def test_channel_detail_reports_safe_status_for_every_enabled_platform(client):
    created = client.post(
        "/api/channels",
        json=_channel_payload(enabled_platforms=["youtube", "instagram"]),
    )
    assert created.status_code == 201
    imported = client.post(
        "/api/channels/history-en/credentials/instagram/import",
        json={
            "access_token": "instagram-token",
            "account_id": "17841400000000000",
            "expires_at": "2026-10-01T00:00:00Z",
        },
    )
    assert imported.status_code == 200

    detail = client.get("/api/channels/history-en")

    assert detail.status_code == 200
    assert detail.json()["credentials"] == {
        "youtube": None,
        "instagram": {
            "platform": "instagram",
            "status": "connected",
            "account_id": "17841400000000000",
            "account_handle": "",
            "verified_at": None,
            "refreshed_at": None,
            "expires_at": "2026-10-01T00:00:00",
            "revoked_at": None,
            "created_at": detail.json()["credentials"]["instagram"]["created_at"],
            "updated_at": detail.json()["credentials"]["instagram"]["updated_at"],
        },
    }
    # Identity and health only. project_id is the OAuth application's cloud
    # project, scopes are OAuth scope URLs, and last_error is raw provider
    # text -- none of them describe the creator's account.
    assert not {"project_id", "scopes", "last_error"} & set(
        detail.json()["credentials"]["instagram"]
    )


def test_channel_can_reuse_a_project_the_creator_already_belongs_to(client):
    project = client.post("/api/projects", json={
        "display_name": "Existing Shorts", "platform": "youtube", "timezone": "UTC",
    })
    assert project.status_code == 201

    created = client.post(
        "/api/channels", json=_channel_payload(project_id=project.json()["id"])
    )

    assert created.status_code == 201
    assert [p["id"] for p in client.get("/api/projects").json()] == [project.json()["id"]]


def test_channel_cannot_be_attached_to_an_unknown_project(client):
    response = client.post(
        "/api/channels", json=_channel_payload(project_id="project-somebody-else")
    )

    assert response.status_code == 404
    assert client.get("/api/channels").json() == []


def test_acknowledge_budget_clears_the_open_overrun(client):
    """200, the shape callers get, and the overrun is actually stamped --
    not just bookkeeping asserted through a raw insert."""
    from engine import db, schema
    from tests.conftest import own_channel

    with db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="hist-en", display_name="History EN", niche_key="history-animation",
            platform_accounts={}, status="ready",
        ))
        own_channel(conn, "hist-en")
        conn.execute(schema.budget_overruns.insert().values(
            channel_id="hist-en", video_id=None, kind="monthly",
            limit_cents=5000, spent_cents=5200,
        ))

    response = client.post("/api/channels/hist-en/budget/acknowledge")

    assert response.status_code == 200
    assert response.json() == {"acknowledged": 1}

    from sqlalchemy import select
    with db.tx() as conn:
        row = conn.execute(select(schema.budget_overruns)).one()
    assert row.acknowledged_at is not None


def test_acknowledge_budget_404s_for_a_channel_the_user_cannot_see(client):
    """This project answers 404 and never 403 -- a user who cannot see a
    channel must not learn it exists. The channel genuinely exists, owned by
    someone else, so this fails if the authorization check is ever removed."""
    from engine import db, schema
    from tests.conftest import own_channel

    with db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="someone-elses", display_name="Not Yours", niche_key="history-animation",
            platform_accounts={}, status="ready",
        ))
        own_channel(conn, "someone-elses", user_id="someone-else")

    response = client.post("/api/channels/someone-elses/budget/acknowledge")

    assert response.status_code == 404


def test_creating_a_channel_on_a_second_niche_leaves_the_workspace_profile_alone(client):
    """The workspace profile is global and hist-en is live on it.

    An unconditional YAML import on channel creation re-activated it under the
    new niche's forms, and every in-flight item on the first channel then
    resolved a config whose form keys it does not have.
    """
    from engine import db, profiles

    created = client.post("/api/channels", json=_channel_payload())
    assert created.status_code == 201
    before = profiles.resolve_for_channel("history-en")
    assert "object_as_lens" in {f["key"] for f in before.forms}

    second = client.post("/api/channels", json=_channel_payload(
        id="science-en", display_name="Science EN", niche_key="science-discovery",
    ))
    assert second.status_code == 201

    after = profiles.resolve_for_channel("history-en")
    assert after.content_hash == before.content_hash
    assert [f["key"] for f in after.forms] == [f["key"] for f in before.forms]

    from sqlalchemy import func, select

    from engine import schema

    with db.tx() as conn:
        versions = conn.execute(
            select(func.count()).select_from(schema.creative_profile_versions)
        ).scalar_one()
    assert versions == 1, "no second workspace version was appended"
