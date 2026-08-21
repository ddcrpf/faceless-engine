from __future__ import annotations

import base64
import json
import secrets
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from engine import db, schema
from engine.projects import create_project, invite_project_member


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'private-beta.db'}")
    monkeypatch.setenv("AUTH_MODE", "private_beta")
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("SECRET_KEY", secrets.token_urlsafe(32))
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://testserver/api/auth/google/callback")
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    db.reset_engine()
    db.create_all()

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as test_client:
        yield test_client
    db.reset_engine()


@pytest.fixture()
def google_verifier(monkeypatch):
    from engine import authentication

    verifier = Mock()
    monkeypatch.setattr(authentication, "verify_google_id_token", verifier)
    return verifier


def _state_for(client: TestClient) -> str:
    response = client.get("/api/auth/google/start", follow_redirects=False)
    assert response.status_code == 307
    return parse_qs(urlparse(response.headers["location"]).query)["state"][0]


def _seed_owner() -> None:
    with db.tx() as conn:
        conn.execute(
            schema.users.insert().values(
                id="user-a", email="me@example.com", display_name="Me"
            )
        )


def _invite(email: str) -> str:
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )
    invitation = invite_project_member(
        actor_user_id="user-a", project_id=project["id"], email=email
    )
    return invitation["id"]


def _complete_google_callback(client: TestClient, state: str):
    return client.get(
        "/api/auth/google/callback", params={"state": state, "code": "test-code"},
        follow_redirects=False,
    )


def test_unknown_google_email_cannot_create_an_account(client, google_verifier):
    google_verifier.return_value = {
        "sub": "sub-1",
        "email": "unknown@example.com",
        "email_verified": True,
        "name": "Unknown",
    }

    response = _complete_google_callback(client, _state_for(client))

    assert response.status_code == 403
    with db.tx() as conn:
        assert conn.execute(select(func.count()).select_from(schema.users)).scalar_one() == 0


def test_invited_email_can_sign_in_and_accepts_pending_membership(client, google_verifier):
    _seed_owner()
    invitation_id = _invite("sister@example.com")
    google_verifier.return_value = {
        "sub": "sub-2",
        "email": "sister@example.com",
        "email_verified": True,
        "name": "Sister",
    }

    response = _complete_google_callback(client, _state_for(client))

    assert response.status_code == 303
    assert client.get("/api/auth/me").json()["email"] == "sister@example.com"
    with db.tx() as conn:
        invitation = conn.execute(
            select(schema.project_invitations).where(
                schema.project_invitations.c.id == invitation_id
            )
        ).one()
        assert invitation.state == "accepted"


def test_session_cookie_identifies_one_user_not_a_shared_password(client, google_verifier):
    _seed_owner()
    google_verifier.return_value = {
        "sub": "sub-1",
        "email": "me@example.com",
        "email_verified": True,
        "name": "Me",
    }

    response = _complete_google_callback(client, _state_for(client))

    assert response.status_code == 303
    assert client.get("/api/auth/me").json() == {
        "id": "user-a", "email": "me@example.com", "display_name": "Me"
    }
    assert "me@example.com" not in response.cookies["engine_session"]


def test_oauth_state_is_single_use_and_never_persisted_raw(client, google_verifier):
    _seed_owner()
    google_verifier.return_value = {
        "sub": "sub-1",
        "email": "me@example.com",
        "email_verified": True,
        "name": "Me",
    }
    state = _state_for(client)

    assert _complete_google_callback(client, state).status_code == 303
    assert _complete_google_callback(client, state).status_code == 400
    with db.tx() as conn:
        attempt = conn.execute(select(schema.auth_oauth_attempts)).one()
    assert state not in repr(dict(attempt._mapping))


def test_google_subject_cannot_change_for_an_existing_email(client, google_verifier):
    _seed_owner()
    with db.tx() as conn:
        conn.execute(
            schema.users.update()
            .where(schema.users.c.id == "user-a")
            .values(google_subject="original-subject")
        )
    google_verifier.return_value = {
        "sub": "different-subject",
        "email": "me@example.com",
        "email_verified": True,
        "name": "Me",
    }

    response = _complete_google_callback(client, _state_for(client))

    assert response.status_code == 403


def test_google_email_must_be_verified(client, google_verifier):
    _seed_owner()
    google_verifier.return_value = {
        "sub": "sub-1",
        "email": "me@example.com",
        "email_verified": False,
    }

    assert _complete_google_callback(client, _state_for(client)).status_code == 403


def test_dev_mode_requires_an_explicit_local_environment(monkeypatch):
    from api.auth import validate_auth_configuration
    from engine.authentication import AuthConfigurationError

    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.delenv("ENVIRONMENT", raising=False)

    with pytest.raises(AuthConfigurationError):
        validate_auth_configuration()
