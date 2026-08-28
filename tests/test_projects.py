from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from engine import cli, schema
from engine.audit import write_audit_event
from engine.projects import (
    ProjectAccessDenied,
    ProjectValidationError,
    accept_pending_invitations,
    create_project,
    invite_project_member,
    list_projects_for_user,
    require_project_member,
    set_stream_enabled,
)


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


def _seed_user(tmp_db, *, user_id: str = "user-a", email: str = "me@example.com"):
    with tmp_db.tx() as conn:
        conn.execute(
            schema.users.insert().values(id=user_id, email=email, display_name="Member")
        )


def test_creator_becomes_full_member_and_gets_platform_streams(tmp_db):
    _seed_user(tmp_db)

    project = create_project(
        actor_user_id="user-a",
        display_name="History Reels",
        platform="instagram",
        timezone="Asia/Kolkata",
        monthly_budget_cents=None,
    )

    assert project["platform"] == "instagram"
    with tmp_db.tx() as conn:
        streams = conn.execute(
            select(schema.project_streams.c.key).where(
                schema.project_streams.c.project_id == project["id"]
            )
        ).scalars().all()
        member = require_project_member(user_id="user-a", project_id=project["id"], conn=conn)
        event = conn.execute(
            select(schema.audit_events.c.kind).where(
                schema.audit_events.c.project_id == project["id"]
            )
        ).scalar_one()

    assert set(streams) == {"instagram_reel", "instagram_feed", "instagram_story"}
    assert member.user_id == "user-a"
    assert event == "project.created"


def test_invitation_is_email_bound_and_idempotent(tmp_db):
    _seed_user(tmp_db)
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )

    first = invite_project_member(
        actor_user_id="user-a", project_id=project["id"], email=" SISTER@EXAMPLE.COM "
    )
    second = invite_project_member(
        actor_user_id="user-a", project_id=project["id"], email="sister@example.com"
    )

    assert first["id"] == second["id"]
    assert first["email"] == "sister@example.com"
    with tmp_db.tx() as conn:
        assert conn.execute(
            select(schema.audit_events.c.kind).where(
                schema.audit_events.c.target_id == first["id"]
            )
        ).scalar_one() == "project.member_invited"


def test_member_cannot_read_another_project(tmp_db):
    _seed_user(tmp_db)
    with tmp_db.tx() as conn:
        with pytest.raises(ProjectAccessDenied):
            require_project_member(user_id="user-a", project_id="project-b", conn=conn)


def test_accept_pending_invitations_matches_normalized_email_and_expiry(tmp_db):
    _seed_user(tmp_db)
    _seed_user(tmp_db, user_id="user-b", email="sister@example.com")
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )
    invitation = invite_project_member(
        actor_user_id="user-a", project_id=project["id"], email="SISTER@EXAMPLE.COM"
    )
    expired_project = create_project(
        actor_user_id="user-a",
        display_name="Expired invitation project",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )
    with tmp_db.tx() as conn:
        conn.execute(
            schema.project_invitations.insert().values(
                id="expired", project_id=expired_project["id"], email="sister@example.com",
                invited_by_user_id="user-a", state="pending",
                expires_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1),
            )
        )

    accepted = accept_pending_invitations(user_id="user-b", email=" SISTER@example.com ")

    assert accepted == [invitation["id"]]
    with tmp_db.tx() as conn:
        membership = require_project_member(user_id="user-b", project_id=project["id"], conn=conn)
        accepted_at = conn.execute(
            select(schema.project_invitations.c.accepted_at).where(
                schema.project_invitations.c.id == invitation["id"]
            )
        ).scalar_one()
    assert membership.invited_by_user_id == "user-a"
    assert accepted_at is not None
    with tmp_db.tx() as conn:
        with pytest.raises(ProjectAccessDenied):
            require_project_member(user_id="user-b", project_id=expired_project["id"], conn=conn)


def test_accept_pending_invitations_requires_the_users_own_email(tmp_db):
    _seed_user(tmp_db)
    _seed_user(tmp_db, user_id="user-b", email="sister@example.com")
    _seed_user(tmp_db, user_id="user-c", email="other@example.com")
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )
    invite_project_member(
        actor_user_id="user-a", project_id=project["id"], email="sister@example.com"
    )

    assert accept_pending_invitations(user_id="user-c", email="sister@example.com") == []
    with tmp_db.tx() as conn:
        with pytest.raises(ProjectAccessDenied):
            require_project_member(user_id="user-c", project_id=project["id"], conn=conn)


def test_member_can_only_toggle_platform_stream_keys(tmp_db):
    _seed_user(tmp_db)
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )

    stream = set_stream_enabled(
        actor_user_id="user-a", project_id=project["id"], key="youtube_short", enabled=True
    )

    assert stream["enabled"] is True
    with pytest.raises(ProjectValidationError):
        set_stream_enabled(
            actor_user_id="user-a", project_id=project["id"], key="instagram_reel", enabled=True
        )


def test_a_new_project_only_enables_streams_it_can_produce(tmp_db):
    _seed_user(tmp_db)
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )

    with tmp_db.tx() as conn:
        streams = {
            row.key: row.enabled
            for row in conn.execute(
                select(schema.project_streams).where(
                    schema.project_streams.c.project_id == project["id"]
                )
            ).all()
        }

    assert streams == {"youtube_short": True, "youtube_longform": False}


def test_turning_on_a_stream_with_no_production_path_is_refused(tmp_db):
    _seed_user(tmp_db)
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )

    with pytest.raises(ProjectValidationError):
        set_stream_enabled(
            actor_user_id="user-a", project_id=project["id"],
            key="youtube_longform", enabled=True,
        )

    # Turning it off stays allowed: that direction promises nothing.
    off = set_stream_enabled(
        actor_user_id="user-a", project_id=project["id"],
        key="youtube_longform", enabled=False,
    )
    assert off["enabled"] is False


def test_audit_writer_redacts_sensitive_keys_and_ignores_malformed_detail(tmp_db):
    _seed_user(tmp_db)
    project = create_project(
        actor_user_id="user-a",
        display_name="History Shorts",
        platform="youtube",
        timezone="UTC",
        monthly_budget_cents=None,
    )
    with tmp_db.tx() as conn:
        event_id = write_audit_event(
            conn,
            actor_user_id="user-a",
            project_id=project["id"],
            kind="project.settings_updated",
            target_type="project",
            target_id=project["id"],
            detail={"kept": "value", "access_token": "redact", "nested": {"password": "redact"}},
        )
        malformed = write_audit_event(
            conn,
            actor_user_id="user-a",
            project_id=project["id"],
            kind="project.settings_updated",
            target_type="project",
            target_id=project["id"],
            detail={"not_json": object()},
        )
        detail = conn.execute(
            select(schema.audit_events.c.detail).where(schema.audit_events.c.id == event_id)
        ).scalar_one()

    assert detail == {"kept": "value", "nested": {}}
    assert malformed is None


def test_project_list_only_contains_memberships(tmp_db):
    _seed_user(tmp_db)
    _seed_user(tmp_db, user_id="user-b", email="other@example.com")
    own_project = create_project(
        actor_user_id="user-a", display_name="Owned", platform="youtube", timezone="UTC",
        monthly_budget_cents=None,
    )
    create_project(
        actor_user_id="user-b", display_name="Other", platform="instagram", timezone="UTC",
        monthly_budget_cents=None,
    )

    assert [project["id"] for project in list_projects_for_user("user-a")] == [own_project["id"]]


def _seed_legacy_project(
    tmp_db, *, channel_id: str = "ch1", project_id: str = "project-legacy"
) -> str:
    """Reproduce the post-migration shape: a bridged channel whose project has no members."""
    with tmp_db.tx() as conn:
        conn.execute(schema.projects.insert().values(
            id=project_id, display_name="History, Animated", platform="youtube",
            timezone="UTC", status="active",
        ))
        conn.execute(schema.channels.insert().values(
            id=channel_id, display_name="History, Animated",
            niche_key="history-animation", platform_accounts={}, project_id=project_id,
        ))
    return project_id


def _user_by_email(tmp_db, email: str):
    with tmp_db.tx() as conn:
        return conn.execute(
            select(schema.users).where(schema.users.c.email == email)
        ).first()


def _is_member(tmp_db, *, user_id: str, project_id: str) -> bool:
    with tmp_db.tx() as conn:
        try:
            require_project_member(user_id=user_id, project_id=project_id, conn=conn)
        except ProjectAccessDenied:
            return False
    return True


def test_bootstrap_user_is_idempotent_and_does_not_create_public_signup(tmp_db, capsys):
    assert cli.main(["private-beta-bootstrap-user", "--email", " Me@Example.com ",
                     "--display-name", "Me"]) == 0
    assert cli.main(["private-beta-bootstrap-user", "--email", "ME@example.com",
                     "--display-name", "Me"]) == 0

    with tmp_db.tx() as conn:
        users = conn.execute(select(schema.users)).all()
    assert len(users) == 1
    assert users[0].email == "me@example.com"
    # An operator-created row is not a signed-in identity; the subject binds at first login.
    assert users[0].google_subject is None
    assert "me@example.com" in capsys.readouterr().out


def test_assign_legacy_projects_adds_member_without_changing_channel(tmp_db):
    legacy_project = _seed_legacy_project(tmp_db)
    cli.main(["private-beta-bootstrap-user", "--email", "me@example.com",
              "--display-name", "Me"])

    assert cli.main(["private-beta-assign-legacy-projects", "--email", "me@example.com"]) == 0

    user = _user_by_email(tmp_db, "me@example.com")
    assert _is_member(tmp_db, user_id=user.id, project_id=legacy_project)
    with tmp_db.tx() as conn:
        channel_project = conn.execute(
            select(schema.channels.c.project_id).where(schema.channels.c.id == "ch1")
        ).scalar_one()
    assert channel_project == legacy_project


def test_assign_legacy_projects_is_idempotent_and_audits_each_assignment(tmp_db):
    legacy_project = _seed_legacy_project(tmp_db)
    cli.main(["private-beta-bootstrap-user", "--email", "me@example.com",
              "--display-name", "Me"])

    assert cli.main(["private-beta-assign-legacy-projects", "--email", "me@example.com"]) == 0
    assert cli.main(["private-beta-assign-legacy-projects", "--email", "me@example.com"]) == 0

    with tmp_db.tx() as conn:
        memberships = conn.execute(
            select(schema.project_members).where(
                schema.project_members.c.project_id == legacy_project
            )
        ).all()
        assignments = conn.execute(
            select(schema.audit_events.c.kind).where(
                schema.audit_events.c.project_id == legacy_project
            )
        ).scalars().all()
    assert len(memberships) == 1
    assert assignments == ["project.legacy_member_assigned"]


def test_assign_legacy_projects_requires_a_bootstrapped_user(tmp_db, capsys):
    legacy_project = _seed_legacy_project(tmp_db)

    assert cli.main(["private-beta-assign-legacy-projects", "--email", "me@example.com"]) == 1

    with tmp_db.tx() as conn:
        assert conn.execute(
            select(schema.project_members).where(
                schema.project_members.c.project_id == legacy_project
            )
        ).all() == []
    assert "me@example.com" in capsys.readouterr().err


def test_assign_legacy_projects_ignores_projects_with_no_channel(tmp_db):
    _seed_user(tmp_db, user_id="user-b", email="other@example.com")
    unbridged = create_project(
        actor_user_id="user-b", display_name="New project", platform="instagram",
        timezone="UTC", monthly_budget_cents=None,
    )
    cli.main(["private-beta-bootstrap-user", "--email", "me@example.com",
              "--display-name", "Me"])

    assert cli.main(["private-beta-assign-legacy-projects", "--email", "me@example.com"]) == 0

    user = _user_by_email(tmp_db, "me@example.com")
    assert not _is_member(tmp_db, user_id=user.id, project_id=unbridged["id"])
