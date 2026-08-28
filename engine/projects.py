"""Transactional private-beta project, membership, invitation, and stream services."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import select

from engine import schema
from engine.audit import write_audit_event
from engine.credentials import project_connection_summaries
from engine.db import tx

_INVITATION_TTL = dt.timedelta(days=7)


class ProjectAccessDenied(RuntimeError):
    pass


class ProjectValidationError(ValueError):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _normalize_email(email: str) -> str:
    normalized = email.strip().lower()
    if not normalized:
        raise ProjectValidationError("email is required")
    return normalized


def _serialize(row) -> dict:
    return dict(row._mapping)


def require_project_member(*, user_id: str, project_id: str, conn):
    member = conn.execute(
        select(schema.project_members).where(
            schema.project_members.c.user_id == user_id,
            schema.project_members.c.project_id == project_id,
        )
    ).first()
    if member is None:
        raise ProjectAccessDenied("project membership is required")
    return member


def create_project_in(
    conn,
    *,
    actor_user_id: str,
    display_name: str,
    platform: str,
    timezone: str,
    monthly_budget_cents: int | None,
) -> dict:
    """Create a project on an open transaction.

    Callers that must create a project and something else atomically -- a
    channel, for instance -- need to share one transaction, or a later failure
    leaves an ownerless project behind.
    """
    if platform not in schema.PROJECT_PLATFORMS:
        raise ProjectValidationError("unsupported project platform")
    if not display_name.strip():
        raise ProjectValidationError("display name is required")

    project_id = str(uuid.uuid4())
    now = _now()
    user = conn.execute(
        select(schema.users.c.id).where(schema.users.c.id == actor_user_id)
    ).first()
    if user is None:
        raise ProjectAccessDenied("project creator is unavailable")
    conn.execute(
        schema.projects.insert().values(
            id=project_id,
            display_name=display_name.strip(),
            platform=platform,
            timezone=timezone,
            monthly_budget_cents=monthly_budget_cents,
            status="active",
            created_at=now,
            updated_at=now,
        )
    )
    conn.execute(
        schema.project_members.insert().values(
            id=str(uuid.uuid4()),
            project_id=project_id,
            user_id=actor_user_id,
            invited_by_user_id=None,
            joined_at=now,
        )
    )
    for key in schema.STREAM_KEYS_BY_PLATFORM[platform]:
        conn.execute(
            schema.project_streams.insert().values(
                id=str(uuid.uuid4()),
                project_id=project_id,
                key=key,
                # A stream nothing can produce starts off, so a new project
                # never shows a destination it cannot deliver to.
                enabled=key in schema.PRODUCIBLE_STREAM_KEYS,
                settings={},
                created_at=now,
                updated_at=now,
            )
        )
    write_audit_event(
        conn,
        actor_user_id=actor_user_id,
        project_id=project_id,
        kind="project.created",
        target_type="project",
        target_id=project_id,
        detail={"platform": platform},
    )
    project = conn.execute(
        select(schema.projects).where(schema.projects.c.id == project_id)
    ).one()
    return _serialize(project)


def create_project(
    *,
    actor_user_id: str,
    display_name: str,
    platform: str,
    timezone: str,
    monthly_budget_cents: int | None,
) -> dict:
    with tx() as conn:
        return create_project_in(
            conn,
            actor_user_id=actor_user_id,
            display_name=display_name,
            platform=platform,
            timezone=timezone,
            monthly_budget_cents=monthly_budget_cents,
        )


def list_projects_for_user(user_id: str) -> list[dict]:
    with tx() as conn:
        projects = conn.execute(
            select(schema.projects)
            .join(
                schema.project_members,
                schema.project_members.c.project_id == schema.projects.c.id,
            )
            .where(schema.project_members.c.user_id == user_id)
            .order_by(schema.projects.c.created_at, schema.projects.c.id)
        ).all()
        connections = project_connection_summaries(conn, [project.id for project in projects])
    return [
        {**_serialize(project), "connection": connections.get(project.id)}
        for project in projects
    ]


def invite_project_member(*, actor_user_id: str, project_id: str, email: str) -> dict:
    normalized_email = _normalize_email(email)
    now = _now()
    with tx() as conn:
        require_project_member(user_id=actor_user_id, project_id=project_id, conn=conn)
        existing = conn.execute(
            select(schema.project_invitations).where(
                schema.project_invitations.c.project_id == project_id,
                schema.project_invitations.c.email == normalized_email,
                schema.project_invitations.c.state == "pending",
            )
        ).first()
        if existing is not None:
            return _serialize(existing)
        invitation_id = str(uuid.uuid4())
        conn.execute(
            schema.project_invitations.insert().values(
                id=invitation_id,
                project_id=project_id,
                email=normalized_email,
                invited_by_user_id=actor_user_id,
                state="pending",
                expires_at=now + _INVITATION_TTL,
                created_at=now,
                updated_at=now,
            )
        )
        write_audit_event(
            conn,
            actor_user_id=actor_user_id,
            project_id=project_id,
            kind="project.member_invited",
            target_type="project_invitation",
            target_id=invitation_id,
            detail={"email": normalized_email},
        )
        invitation = conn.execute(
            select(schema.project_invitations).where(
                schema.project_invitations.c.id == invitation_id
            )
        ).one()
    return _serialize(invitation)


def accept_pending_invitations(*, user_id: str, email: str) -> list[str]:
    normalized_email = _normalize_email(email)
    now = _now()
    accepted_ids: list[str] = []
    with tx() as conn:
        user_email = conn.execute(
            select(schema.users.c.email).where(schema.users.c.id == user_id)
        ).scalar_one_or_none()
        if user_email is None or _normalize_email(user_email) != normalized_email:
            return accepted_ids
        invitations = conn.execute(
            select(schema.project_invitations).where(
                schema.project_invitations.c.email == normalized_email,
                schema.project_invitations.c.state == "pending",
                schema.project_invitations.c.expires_at > now,
            )
        ).all()
        for invitation in invitations:
            member = conn.execute(
                select(schema.project_members.c.id).where(
                    schema.project_members.c.project_id == invitation.project_id,
                    schema.project_members.c.user_id == user_id,
                )
            ).first()
            if member is None:
                conn.execute(
                    schema.project_members.insert().values(
                        id=str(uuid.uuid4()),
                        project_id=invitation.project_id,
                        user_id=user_id,
                        invited_by_user_id=invitation.invited_by_user_id,
                        joined_at=now,
                    )
                )
            result = conn.execute(
                schema.project_invitations.update()
                .where(
                    schema.project_invitations.c.id == invitation.id,
                    schema.project_invitations.c.state == "pending",
                )
                .values(state="accepted", accepted_at=now, updated_at=now)
            )
            if result.rowcount != 1:
                continue
            write_audit_event(
                conn,
                actor_user_id=user_id,
                project_id=invitation.project_id,
                kind="project.invitation_accepted",
                target_type="project_invitation",
                target_id=invitation.id,
                detail={},
            )
            accepted_ids.append(invitation.id)
    return accepted_ids


def set_stream_enabled(
    *, actor_user_id: str, project_id: str, key: str, enabled: bool
) -> dict:
    with tx() as conn:
        require_project_member(user_id=actor_user_id, project_id=project_id, conn=conn)
        project = conn.execute(
            select(schema.projects).where(schema.projects.c.id == project_id)
        ).first()
        if project is None:
            raise ProjectAccessDenied("project is unavailable")
        if key not in schema.STREAM_KEYS_BY_PLATFORM[project.platform]:
            raise ProjectValidationError("stream key is not supported by this platform")
        if enabled and key not in schema.PRODUCIBLE_STREAM_KEYS:
            # Refused at the source rather than hidden in the UI: enabling this
            # would promise a destination with no production path behind it.
            raise ProjectValidationError(
                "this format cannot be produced yet, so it cannot be turned on"
            )
        result = conn.execute(
            schema.project_streams.update()
            .where(
                schema.project_streams.c.project_id == project_id,
                schema.project_streams.c.key == key,
            )
            .values(enabled=enabled, updated_at=_now())
        )
        if result.rowcount != 1:
            raise ProjectValidationError("project stream is unavailable")
        stream = conn.execute(
            select(schema.project_streams).where(
                schema.project_streams.c.project_id == project_id,
                schema.project_streams.c.key == key,
            )
        ).one()
        write_audit_event(
            conn,
            actor_user_id=actor_user_id,
            project_id=project_id,
            kind="project.stream_enabled",
            target_type="project_stream",
            target_id=stream.id,
            detail={"key": key, "enabled": enabled},
        )
    return _serialize(stream)


def bootstrap_user(*, email: str, display_name: str | None = None) -> dict:
    """Operator-only account creation. There is no public signup path.

    Deliberately never sets `google_subject`: the subject binds on the user's
    first verified Google sign-in, so a bootstrap row cannot pre-claim someone
    else's identity. Re-running leaves an existing row untouched.
    """
    normalized_email = _normalize_email(email)
    now = _now()
    with tx() as conn:
        existing = conn.execute(
            select(schema.users).where(schema.users.c.email == normalized_email)
        ).first()
        if existing is not None:
            return _serialize(existing)
        user_id = str(uuid.uuid4())
        conn.execute(
            schema.users.insert().values(
                id=user_id,
                email=normalized_email,
                display_name=display_name,
                created_at=now,
            )
        )
        write_audit_event(
            conn,
            actor_user_id=user_id,
            project_id=None,
            kind="user.bootstrapped",
            target_type="user",
            target_id=user_id,
            detail={"email": normalized_email},
        )
        user = conn.execute(
            select(schema.users).where(schema.users.c.id == user_id)
        ).one()
    return _serialize(user)


def assign_legacy_projects(*, email: str) -> list[str]:
    """Give one bootstrapped owner membership of every channel-bridged project.

    The channel-to-project migration deliberately creates no memberships, so
    this is the only path by which a migrated project gains an owner. Channels
    are read, never written: the bridge column stays exactly as migrated.
    """
    normalized_email = _normalize_email(email)
    now = _now()
    assigned: list[str] = []
    with tx() as conn:
        user_id = conn.execute(
            select(schema.users.c.id).where(schema.users.c.email == normalized_email)
        ).scalar_one_or_none()
        if user_id is None:
            raise ProjectValidationError(
                f"no bootstrapped private-beta user for {normalized_email}"
            )
        project_ids = conn.execute(
            select(schema.channels.c.project_id)
            .where(schema.channels.c.project_id.is_not(None))
            .order_by(schema.channels.c.id)
        ).scalars().all()
        for project_id in project_ids:
            member = conn.execute(
                select(schema.project_members.c.id).where(
                    schema.project_members.c.project_id == project_id,
                    schema.project_members.c.user_id == user_id,
                )
            ).first()
            if member is not None:
                continue
            member_id = str(uuid.uuid4())
            conn.execute(
                schema.project_members.insert().values(
                    id=member_id,
                    project_id=project_id,
                    user_id=user_id,
                    invited_by_user_id=None,
                    joined_at=now,
                )
            )
            write_audit_event(
                conn,
                actor_user_id=user_id,
                project_id=project_id,
                kind="project.legacy_member_assigned",
                target_type="project_member",
                target_id=member_id,
                detail={"email": normalized_email},
            )
            assigned.append(project_id)
    return assigned
