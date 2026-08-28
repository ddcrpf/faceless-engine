from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException
from sqlalchemy import desc, select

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
    v = schema.videos
    with tx() as conn:
        rows = conn.execute(
            select(v.c.id, v.c.state_before_failure, v.c.attempts, v.c.last_error)
            .where(
                v.c.state == State.FAILED.value,
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
        ).all()
    return [_serialize(r) for r in rows]


@router.get("/ops/worker-runs")
def get_worker_runs(user: CurrentUserDep):
    wr, v = schema.worker_runs, schema.videos
    with tx() as conn:
        rows = conn.execute(
            # Explicit columns, not select(wr): the row carries lease_token and
            # leased_by, and AGENTS.md forbids serializing a worker lease over a
            # runtime API. A lease is the capability that completes worker work.
            select(
                wr.c.id, wr.c.worker, wr.c.video_id, wr.c.state, wr.c.ok,
                wr.c.duration_ms, wr.c.cost_cents, wr.c.error, wr.c.started_at,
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
