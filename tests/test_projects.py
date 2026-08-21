from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from engine import schema


def test_private_beta_tables_have_project_scoping_constraints():
    assert {"users", "projects", "project_members", "project_invitations",
            "project_streams", "project_connections", "auth_oauth_attempts",
            "audit_events"} <= set(schema.metadata.tables)
    assert {"project_id"} <= set(schema.channels.c.keys())
    assert schema.project_members.c.project_id.foreign_keys


def test_project_stream_keys_are_unique_per_project(tmp_db):
    with tmp_db.tx() as conn:
        conn.execute(schema.projects.insert().values(
            id="project-a", display_name="A", platform="youtube",
            timezone="UTC", status="active",
        ))
        conn.execute(schema.project_streams.insert().values(
            id="stream-a", project_id="project-a", key="youtube_short",
            enabled=True, settings={},
        ))
        with pytest.raises(IntegrityError):
            conn.execute(schema.project_streams.insert().values(
                id="stream-b", project_id="project-a", key="youtube_short",
                enabled=True, settings={},
            ))


def test_project_platform_is_constrained_to_known_values(tmp_db):
    with tmp_db.tx() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(schema.projects.insert().values(
                id="project-x", display_name="X", platform="tiktok",
                timezone="UTC", status="active",
            ))


def test_a_channel_maps_to_at_most_one_project(tmp_db):
    with tmp_db.tx() as conn:
        conn.execute(schema.projects.insert().values(
            id="project-a", display_name="A", platform="youtube",
            timezone="UTC", status="active",
        ))
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="One", niche_key="history-animation",
            platform_accounts={}, project_id="project-a",
        ))
        with pytest.raises(IntegrityError):
            conn.execute(schema.channels.insert().values(
                id="ch2", display_name="Two", niche_key="history-animation",
                platform_accounts={}, project_id="project-a",
            ))


def test_only_one_pending_invitation_per_project_and_email(tmp_db):
    import datetime as dt

    expires = dt.datetime(2026, 9, 1, tzinfo=dt.timezone.utc)
    with tmp_db.tx() as conn:
        conn.execute(schema.users.insert().values(
            id="user-a", email="me@example.com", display_name="Me",
        ))
        conn.execute(schema.projects.insert().values(
            id="project-a", display_name="A", platform="instagram",
            timezone="Asia/Kolkata", status="active",
        ))
        conn.execute(schema.project_invitations.insert().values(
            id="inv-a", project_id="project-a", email="sister@example.com",
            invited_by_user_id="user-a", state="pending", expires_at=expires,
        ))
        # A revoked invitation must not block a fresh one for the same email.
        conn.execute(schema.project_invitations.insert().values(
            id="inv-b", project_id="project-a", email="sister@example.com",
            invited_by_user_id="user-a", state="revoked", expires_at=expires,
        ))
        with pytest.raises(IntegrityError):
            conn.execute(schema.project_invitations.insert().values(
                id="inv-c", project_id="project-a", email="sister@example.com",
                invited_by_user_id="user-a", state="pending", expires_at=expires,
            ))
