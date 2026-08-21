from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import desc, select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import video_project_or_404
from engine import schema, storage
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


@router.get("/videos/{video_id}/asset/{kind}")
def get_asset(user: CurrentUserDep, video_id: str, kind: str):
    a = schema.assets
    with tx() as conn:
        video_project_or_404(conn, user_id=user.id, video_id=video_id)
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
