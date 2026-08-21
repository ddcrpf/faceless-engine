"""Read-model aggregations for the immutable spend ledger."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter
from sqlalchemy import func, select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import visible_channel_ids
from engine import schema
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


def _filters(user_id: str, channel_id: str | None, since: dt.datetime | None):
    # The membership filter is always applied, so an explicit ?channel_id= can
    # only ever narrow the caller's own projects, never reach outside them.
    filters = [schema.cost_events.c.channel_id.in_(visible_channel_ids(user_id))]
    if channel_id is not None:
        filters.append(schema.cost_events.c.channel_id == channel_id)
    if since is not None:
        filters.append(schema.cost_events.c.created_at >= since)
    return filters


@router.get("/costs")
def costs(
    user: CurrentUserDep,
    channel_id: str | None = None,
    since: dt.datetime | None = None,
) -> dict:
    e, v, t = schema.cost_events, schema.videos, schema.topics
    filters = _filters(user.id, channel_id, since)
    cents = func.sum(e.c.cents).label("cents")
    calls = func.count().label("calls")

    with tx() as conn:
        total_cents = float(conn.execute(
            select(func.coalesce(func.sum(e.c.cents), 0.0)).where(*filters)
        ).scalar_one())
        by_provider_rows = conn.execute(
            select(e.c.provider, cents, calls)
            .where(*filters)
            .group_by(e.c.provider)
            .order_by(cents.desc())
        ).all()
        by_stage_rows = conn.execute(
            select(e.c.kind, cents, calls)
            .where(*filters)
            .group_by(e.c.kind)
            .order_by(cents.desc())
        ).all()
        by_channel_rows = conn.execute(
            select(e.c.channel_id, cents)
            .where(*filters)
            .group_by(e.c.channel_id)
            .order_by(cents.desc())
        ).all()
        by_video_rows = conn.execute(
            select(e.c.video_id, t.c.title, cents)
            .select_from(e.join(v, e.c.video_id == v.c.id).join(t, v.c.topic_id == t.c.id))
            .where(*filters)
            .group_by(e.c.video_id, t.c.title)
            .order_by(cents.desc())
        ).all()
        recent_rows = conn.execute(
            select(e.c.created_at, e.c.provider, e.c.kind, e.c.cents)
            .where(*filters)
            .order_by(e.c.created_at.desc())
            .limit(20)
        ).all()

    return {
        "total_cents": total_cents,
        "by_provider": [
            {"provider": row.provider, "cents": float(row.cents), "calls": row.calls}
            for row in by_provider_rows
        ],
        "by_stage": [
            {
                "kind": row.kind,
                "cents": float(row.cents),
                "calls": row.calls,
                "mean_cents": float(row.cents) / row.calls,
            }
            for row in by_stage_rows
        ],
        "by_channel": [
            {"channel_id": row.channel_id, "cents": float(row.cents)} for row in by_channel_rows
        ],
        "by_video": [
            {"video_id": row.video_id, "title": row.title, "cents": float(row.cents)}
            for row in by_video_rows
        ],
        "recent": [
            {
                "created_at": row.created_at,
                "provider": row.provider,
                "kind": row.kind,
                "cents": float(row.cents),
            }
            for row in recent_rows
        ],
    }
