from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Query
from sqlalchemy import or_, select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import visible_channel_ids
from engine import schema
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


def _month_bounds(month: str | None) -> tuple[dt.datetime, dt.datetime]:
    """Resolve a 'YYYY-MM' string to a half-open [start, end) datetime range."""
    today = dt.date.today()
    if month:
        year, mon = (int(p) for p in month.split("-", 1))
    else:
        year, mon = today.year, today.month
    start = dt.datetime(year, mon, 1)
    end = dt.datetime(year + (mon == 12), (mon % 12) + 1, 1)
    return start, end


def _event(row) -> dict:
    """Collapse a publication row into a single dated calendar event.

    published_at wins over scheduled_for: once something is live, the date that
    matters is when it actually went out, not when it was meant to.
    """
    published = row.published_at
    when = published or row.scheduled_for
    return {
        "video_id": row.video_id,
        "title": row.title,
        "channel_id": row.channel_id,
        "channel_name": row.channel_name,
        "platform": row.platform,
        "kind": "published" if published else "scheduled",
        "date": when.date().isoformat(),
    }


@router.get("/calendar")
def get_calendar(
    user: CurrentUserDep,
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
):
    """Publication schedule for one month, as flat dated events.

    Backs the Production Calendar on Overview. Grouping by day is left to the
    client so it can lay out empty days without a second round trip.
    """
    start, end = _month_bounds(month)
    p, v, t, c = schema.publications, schema.videos, schema.topics, schema.channels
    in_range = [
        col.is_not(None) & (col >= start) & (col < end)
        for col in (p.c.published_at, p.c.scheduled_for)
    ]
    with tx() as conn:
        rows = conn.execute(
            select(
                p.c.video_id, p.c.platform, p.c.scheduled_for, p.c.published_at,
                v.c.channel_id,
                t.c.title,
                c.c.display_name.label("channel_name"),
            )
            .select_from(
                p.join(v, p.c.video_id == v.c.id)
                .join(t, v.c.topic_id == t.c.id)
                .join(c, v.c.channel_id == c.c.id)
            )
            .where(
                or_(*in_range),
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
        ).all()
    events = [_event(r) for r in rows]
    events.sort(key=lambda e: (e["date"], e["channel_name"], e["platform"]))
    return {"month": start.strftime("%Y-%m"), "events": events}
