"""The single project-authorization lookup for the HTTP layer.

Every read and every mutation resolves ownership through this module. A route
that writes its own project lookup is a route that will eventually write a
weaker one, so the guards below are deliberately the only ones that exist.

Each guard raises a target-specific 404 rather than 403: a 403 confirms that
the record exists, which is enough to enumerate another member's projects,
channels, videos, and publications.
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import Select, select

from engine import schema


def visible_project_ids(user_id: str) -> Select:
    """Subquery of the projects this user is a member of."""
    return select(schema.project_members.c.project_id).where(
        schema.project_members.c.user_id == user_id
    )


def visible_channel_ids(user_id: str) -> Select:
    """Subquery of channels reachable through membership.

    A channel with no `project_id` is reachable by nobody. That is intentional:
    an ownerless channel is a migration or bootstrap gap, not a public one.
    """
    return select(schema.channels.c.id).where(
        schema.channels.c.project_id.in_(visible_project_ids(user_id))
    )


def visible_video_ids(user_id: str) -> Select:
    return select(schema.videos.c.id).where(
        schema.videos.c.channel_id.in_(visible_channel_ids(user_id))
    )


def project_or_404(conn, *, user_id: str, project_id: str):
    row = conn.execute(
        select(schema.projects)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.projects.c.id,
        )
        .where(
            schema.projects.c.id == project_id,
            schema.project_members.c.user_id == user_id,
        )
    ).first()
    if row is None:
        raise HTTPException(404, "project not found")
    return row


def channel_project_or_404(conn, *, user_id: str, channel_id: str):
    row = conn.execute(
        select(schema.channels).where(
            schema.channels.c.id == channel_id,
            schema.channels.c.project_id.in_(visible_project_ids(user_id)),
        )
    ).first()
    if row is None:
        raise HTTPException(404, "channel not found")
    return row


def video_project_or_404(conn, *, user_id: str, video_id: str):
    row = conn.execute(
        select(schema.videos).where(
            schema.videos.c.id == video_id,
            schema.videos.c.channel_id.in_(visible_channel_ids(user_id)),
        )
    ).first()
    if row is None:
        raise HTTPException(404, "video not found")
    return row


def publication_project_or_404(conn, *, user_id: str, publication_id: int):
    row = conn.execute(
        select(schema.publications).where(
            schema.publications.c.id == publication_id,
            schema.publications.c.channel_id.in_(visible_channel_ids(user_id)),
        )
    ).first()
    if row is None:
        raise HTTPException(404, "publication not found")
    return row
