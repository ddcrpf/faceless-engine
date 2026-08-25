"""Post an approved reply, exactly once.

Spec 6.3 puts comment replies in the same class as publishing: a durable
external operation. The failure that matters is not an error -- it is an
UNKNOWN outcome, where the reply is live and the caller never learned its id.
Retrying that is how one approval becomes two public replies.

So an unknown outcome is never retried blindly. It is resolved by asking
Instagram what replies exist, which is the same shape as resolving a lost Reel
publish against the media listing.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid

from sqlalchemy import select

from engine import schema
from engine.db import tx
from engine.platforms.instagram import InstagramClient
from engine.platforms.instagram_transport import (
    PublishDefinitelyRejected,
    PublishOutcomeUnknown,
)

log = logging.getLogger(__name__)


def reconcile_reply(client, comment_id: str, text: str) -> str | None:
    """Did our reply already post? Returns its id, or None.

    Matching on text is imprecise if the same reply is sent twice deliberately,
    which the approval gate makes impossible -- one approval, one text.
    """
    for reply in client.comment_replies(comment_id):
        if str(reply.get("text", "")).strip() == text.strip():
            return str(reply.get("id"))
    return None


def post_approved_for_channel(channel_id: str, *, transport=None) -> int:
    client = InstagramClient.for_channel(channel_id, transport=transport)
    c, p = schema.instagram_comments, schema.publications

    with tx() as conn:
        approved = conn.execute(
            select(c.c.id, c.c.platform_comment_id, c.c.approved_reply,
                   c.c.reply_operation_id)
            .select_from(c.join(p, c.c.publication_id == p.c.id))
            .where(p.c.channel_id == channel_id, c.c.state == "approved")
            .order_by(c.c.decided_at)
        ).all()

    posted = 0
    for row in approved:
        if not row.approved_reply:
            continue

        # An operation id persisted BEFORE the call is what marks this attempt
        # as having been made at all, so a crash mid-call is distinguishable
        # from never having started.
        if row.reply_operation_id:
            existing = reconcile_reply(
                client, row.platform_comment_id, row.approved_reply
            )
            if existing:
                _mark_replied(row.id, existing)
                posted += 1
                continue
        else:
            with tx() as conn:
                conn.execute(c.update().where(c.c.id == row.id).values(
                    reply_operation_id=str(uuid.uuid4())
                ))

        try:
            reply_id = client.reply_to_comment(
                row.platform_comment_id, message=row.approved_reply
            )
        except PublishOutcomeUnknown:
            # The reply may be live. Leave the row approved with its operation
            # id set; the next run reconciles rather than reposting.
            log.warning("reply outcome unknown for comment %s", row.id)
            with tx() as conn:
                conn.execute(c.update().where(c.c.id == row.id).values(
                    last_error="reply.outcome_unknown"
                ))
            continue
        except PublishDefinitelyRejected:
            log.exception("reply rejected for comment %s", row.id)
            with tx() as conn:
                conn.execute(c.update().where(c.c.id == row.id).values(
                    last_error="reply.rejected"
                ))
            continue

        _mark_replied(row.id, reply_id)
        posted += 1
    return posted


def _mark_replied(comment_id: int, reply_id: str) -> None:
    with tx() as conn:
        conn.execute(
            schema.instagram_comments.update()
            .where(schema.instagram_comments.c.id == comment_id)
            .values(
                state="replied", platform_reply_id=reply_id,
                replied_at=dt.datetime.now(dt.timezone.utc), last_error=None,
            )
        )
