import base64
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'channels.db'}")
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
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


def test_channel_rejects_instagram_until_safe_adapter_exists(client):
    response = client.post(
        "/api/channels",
        json=_channel_payload(enabled_platforms=["youtube", "instagram"]),
    )

    assert response.status_code == 422
    assert "instagram publishing is not available" in response.json()["detail"]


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
    assert response.json()["credentials"] == {"youtube": None}
