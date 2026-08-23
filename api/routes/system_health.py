"""Safe, authenticated health information for the product surface."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import desc, select
from sqlalchemy.exc import SQLAlchemyError

from api.deps import CurrentUserDep, require_current_user
from api.project_access import visible_channel_ids
from engine import schema
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


@router.get("/system-health")
def system_health(user: CurrentUserDep):
    checked_at = _now()
    try:
        with tx() as conn:
            latest = conn.execute(
                select(
                    schema.worker_runs.c.worker,
                    schema.worker_runs.c.state,
                    schema.worker_runs.c.ok,
                    schema.worker_runs.c.started_at,
                )
                .select_from(
                    schema.worker_runs.join(
                        schema.videos,
                        schema.worker_runs.c.video_id == schema.videos.c.id,
                    )
                )
                .where(schema.videos.c.channel_id.in_(visible_channel_ids(user.id)))
                .order_by(desc(schema.worker_runs.c.started_at))
                .limit(1)
            ).first()
    except SQLAlchemyError:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "checked_at": checked_at,
                "api": {"status": "healthy"},
                "database": {"status": "unavailable"},
                "latest_worker_activity": None,
            },
        )

    activity = None
    if latest is not None:
        activity = {
            "worker": latest.worker,
            "state": latest.state,
            "ok": latest.ok,
            "started_at": latest.started_at.isoformat(),
        }
    return {
        "status": "healthy",
        "checked_at": checked_at,
        "api": {"status": "healthy"},
        "database": {"status": "healthy"},
        "latest_worker_activity": activity,
    }
