from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException
from sqlalchemy import desc, select

from api.deps import require_auth
from engine import pipeline, schema
from engine.db import tx
from engine.states import State

router = APIRouter(dependencies=[require_auth])


def _serialize(row) -> dict:
    d = dict(row._mapping)
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/ops/failed")
def get_failed():
    v = schema.videos
    with tx() as conn:
        rows = conn.execute(
            select(v.c.id, v.c.state_before_failure, v.c.attempts, v.c.last_error)
            .where(v.c.state == State.FAILED.value)
        ).all()
    return [_serialize(r) for r in rows]


@router.get("/ops/worker-runs")
def get_worker_runs():
    wr = schema.worker_runs
    with tx() as conn:
        rows = conn.execute(
            select(wr).order_by(desc(wr.c.started_at)).limit(50)
        ).all()
    return [_serialize(r) for r in rows]


@router.post("/ops/{video_id}/retry")
def retry_video(video_id: str):
    try:
        with tx() as conn:
            pipeline.retry(conn, video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}
