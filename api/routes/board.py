from __future__ import annotations

import datetime as dt

from fastapi import APIRouter
from sqlalchemy import select

from api.deps import require_auth
from engine import pipeline, schema
from engine.credentials import connected_platforms_by_channel
from engine.db import tx
from engine.states import State

router = APIRouter(dependencies=[require_auth])

_SKIP = {State.TOPIC_REJECTED.value, State.KILLED.value}


def _serialize(row) -> dict:
    d = dict(row._mapping)
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/board")
def get_board():
    return {"counts": pipeline.board()}


@router.get("/videos")
def get_videos():
    v, t, c = schema.videos, schema.topics, schema.channels
    with tx() as conn:
        rows = conn.execute(
            select(
                v.c.id, v.c.state, v.c.form_key, v.c.channel_id,
                v.c.updated_at,
                t.c.title,
                c.c.display_name.label("channel_name"),
            )
            .select_from(v.join(t, v.c.topic_id == t.c.id).join(c, v.c.channel_id == c.c.id))
            .where(v.c.state.notin_(_SKIP))
            .order_by(v.c.updated_at.desc())
        ).all()
        connected = connected_platforms_by_channel(conn, {r.channel_id for r in rows})
    return [
        {**_serialize(r), "connected_platforms": connected.get(r.channel_id, [])}
        for r in rows
    ]
