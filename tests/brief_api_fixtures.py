"""Shared fixtures for the production-draft product API tests.

One authenticated member, one project with an imported profile, one ready
channel, and one draft. Extracted so the read-contract tests exercise the same
membership boundary the lifecycle tests do, rather than a second seed that
could drift from it.
"""

from __future__ import annotations

import pytest


@pytest.fixture()
def api(tmp_path, monkeypatch, fake_storage):
    """An authenticated member, one project with an imported profile, one draft."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'briefs.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from fastapi.testclient import TestClient

    from engine import db, schema
    from engine.profiles.importer import import_yaml_as_workspace

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.users.insert().values(
                id="dev-user", email="dev@example.com", display_name="Dev"
            )
        )
        conn.execute(
            schema.projects.insert().values(
                id="project-1", display_name="Salt histories", platform="youtube",
                timezone="UTC", status="active", monthly_budget_cents=50_000,
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="member-1", project_id="project-1", user_id="dev-user"
            )
        )
        conn.execute(
            schema.project_streams.insert().values(
                id="stream-1", project_id="project-1", key="youtube_short",
                enabled=True, settings={},
            )
        )
        conn.execute(
            schema.channels.insert().values(
                id="ch1", display_name="Channel One", niche_key="history-animation",
                platform_accounts={}, project_id="project-1", status="ready",
            )
        )
        conn.execute(
            schema.channel_credentials.insert().values(
                channel_id="ch1", platform="youtube",
                ciphertext=b"credential-ciphertext", nonce=b"credential-nonce",
                key_version="v1",
                metadata={"account_id": "UC-1", "account_handle": "@one"},
                status="connected", scopes=["upload"],
            )
        )
        import_yaml_as_workspace(conn, "history-animation")

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as client:
        yield client
    db.reset_engine()


@pytest.fixture()
def draft(api):
    response = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": "draft-1"},
        json={"brief": {"core_idea": "भारत की पहली रेल"}},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]
