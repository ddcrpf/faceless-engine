from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import desc, select

from api.deps import require_auth
from engine import schema, storage
from engine.db import tx

router = APIRouter(dependencies=[require_auth])


@router.get("/videos/{video_id}/asset/{kind}")
def get_asset(video_id: str, kind: str):
    a = schema.assets
    with tx() as conn:
        row = conn.execute(
            select(a.c.uri)
            .where(a.c.video_id == video_id, a.c.kind == kind)
            .order_by(desc(a.c.created_at)).limit(1)
        ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Asset not found")
    try:
        return {"url": storage.presigned_url(row[0])}
    except KeyError as exc:
        # storage.py reads os.environ[...] directly. An unconfigured backend is
        # an operator problem, not a missing asset -- the UI must show them
        # differently or a broken pipeline looks like an idle one.
        raise HTTPException(
            status_code=503, detail=f"storage not configured: {exc}"
        ) from exc
