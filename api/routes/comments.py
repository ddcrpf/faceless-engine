"""The comment approval gate.

Approving records the decision and the final text -- it never posts. A slow or
failing Instagram call must never block a member's decision, and a decision
already made must not be lost because a post failed. Posting is a separate,
durable step (`engine.comment_replies`) that only ever looks at rows already
sitting in `approved`.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import visible_channel_ids
from engine import schema
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: str | None = None


class RejectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _comment_or_404(conn, *, user_id: str, comment_id: int):
    c, p = schema.instagram_comments, schema.publications
    row = conn.execute(
        select(c)
        .select_from(c.join(p, c.c.publication_id == p.c.id))
        .where(
            c.c.id == comment_id,
            p.c.channel_id.in_(visible_channel_ids(user_id)),
        )
    ).first()
    if row is None:
        raise HTTPException(404, "comment not found")
    return row


@router.get("/comments")
def get_comments(user: CurrentUserDep):
    c, p = schema.instagram_comments, schema.publications
    with tx() as conn:
        rows = conn.execute(
            select(c)
            .select_from(c.join(p, c.c.publication_id == p.c.id))
            .where(p.c.channel_id.in_(visible_channel_ids(user.id)))
            .order_by(c.c.posted_at)
        ).all()
    return [dict(row._mapping) for row in rows]


@router.post("/comments/{comment_id}/approve")
def approve_comment(user: CurrentUserDep, comment_id: int, body: ApproveBody):
    with tx() as conn:
        row = _comment_or_404(conn, user_id=user.id, comment_id=comment_id)
        conn.execute(
            schema.instagram_comments.update()
            .where(schema.instagram_comments.c.id == comment_id)
            .values(
                state="approved",
                approved_reply=body.reply if body.reply is not None else row.draft_reply,
                decided_by=user.id,
                decided_at=dt.datetime.now(dt.timezone.utc),
            )
        )
    return {"state": "approved"}


@router.post("/comments/{comment_id}/reject")
def reject_comment(user: CurrentUserDep, comment_id: int, body: RejectBody):
    with tx() as conn:
        _comment_or_404(conn, user_id=user.id, comment_id=comment_id)
        conn.execute(
            schema.instagram_comments.update()
            .where(schema.instagram_comments.c.id == comment_id)
            .values(
                state="rejected",
                decided_by=user.id,
                decided_at=dt.datetime.now(dt.timezone.utc),
            )
        )
    return {"state": "rejected"}
