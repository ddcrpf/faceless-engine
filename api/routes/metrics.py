from __future__ import annotations

import datetime as dt

from fastapi import APIRouter
from sqlalchemy import desc, select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import visible_channel_ids
from engine import schema
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


def _serialize(row) -> dict:
    d = dict(row._mapping)
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/metrics")
def get_metrics(user: CurrentUserDep):
    p, m, t, v = (
        schema.publications, schema.metric_snapshots,
        schema.topics, schema.videos,
    )
    with tx() as conn:
        rows = conn.execute(
            select(
                t.c.title, v.c.form_key, p.c.platform, p.c.url,
                p.c.variant_key, m.c.horizon, m.c.views, m.c.ctr,
                m.c.avg_view_pct, p.c.published_at,
            )
            .select_from(
                m.join(p, m.c.publication_id == p.c.id)
                 .join(v, p.c.video_id == v.c.id)
                 .join(t, v.c.topic_id == t.c.id)
            )
            .where(v.c.channel_id.in_(visible_channel_ids(user.id)))
            .order_by(desc(p.c.published_at)).limit(200)
        ).all()
    return [_serialize(r) for r in rows]
