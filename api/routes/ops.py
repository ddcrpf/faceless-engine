from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException
from sqlalchemy import desc, select

from api import creator_language
from api.deps import CurrentUserDep, require_current_user
from api.project_access import video_project_or_404, visible_channel_ids
from engine import pipeline, schema
from engine.db import tx
from engine.states import State

router = APIRouter(dependencies=[require_current_user])


def _serialize(row) -> dict:
    d = dict(row._mapping)
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/ops/failed")
def get_failed(user: CurrentUserDep):
    """Videos that used up their attempts.

    `last_error` and `state_before_failure` stay server-side: the first is raw
    exception text, the second is a backend state name. There is no operator
    role to gate them behind -- membership is all-or-nothing -- so the detail
    lives in the logs and the CLI instead.
    """
    v, t = schema.videos, schema.topics
    with tx() as conn:
        rows = conn.execute(
            select(v.c.id, v.c.attempts, v.c.hold_reason, v.c.updated_at, t.c.title)
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(
                v.c.state == State.FAILED.value,
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
        ).all()
    return [
        {
            "id": row.id,
            # The title, so a surface has something to name the video by other
            # than its identifier.
            "title": row.title,
            "attempts": row.attempts,
            "updated_at": row.updated_at.isoformat(),
            "reason": creator_language.stopped_reason(row.hold_reason, row.attempts),
        }
        for row in rows
    ]


@router.get("/ops/worker-runs")
def get_worker_runs(user: CurrentUserDep):
    wr, v = schema.worker_runs, schema.videos
    with tx() as conn:
        rows = conn.execute(
            # Explicit columns, not select(wr): the row carries lease_token and
            # leased_by, and AGENTS.md forbids serializing a worker lease over a
            # runtime API. A lease is the capability that completes worker work.
            # `error` is excluded for the same reason as videos.last_error --
            # it is the raw exception text the worker raised.
            select(
                wr.c.id, wr.c.worker, wr.c.video_id, wr.c.ok,
                wr.c.duration_ms, wr.c.cost_cents, wr.c.started_at,
            )
            .select_from(wr.join(v, wr.c.video_id == v.c.id))
            .where(v.c.channel_id.in_(visible_channel_ids(user.id)))
            .order_by(desc(wr.c.started_at)).limit(50)
        ).all()
    return [_serialize(r) for r in rows]


@router.post("/ops/{video_id}/retry")
def retry_video(user: CurrentUserDep, video_id: str):
    try:
        with tx() as conn:
            video_project_or_404(conn, user_id=user.id, video_id=video_id)
            pipeline.retry(conn, video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}
