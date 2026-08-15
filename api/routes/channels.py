from __future__ import annotations

import datetime as dt

from fastapi import APIRouter
from sqlalchemy import select

from api.deps import require_auth
from engine import schema
from engine.db import tx

router = APIRouter(dependencies=[require_auth])


def _serialize(row) -> dict:
    d = dict(row._mapping)
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/channels")
def get_channels():
    with tx() as conn:
        rows = conn.execute(select(schema.channels)).all()
    return [_serialize(r) for r in rows]
