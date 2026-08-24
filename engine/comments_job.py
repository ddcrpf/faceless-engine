"""Poll Instagram for comments on live publications.

Polling rather than webhooks: Meta's `comments` webhook needs Advanced Access,
Business Verification, a public account and a signature-verifying HTTPS
endpoint. A cron job matches how propose, renderer and the metrics job already
work and adds no new moving parts.

Fetching is free and read-only. Nothing here spends money -- drafting does, and
that is a separate worker so a polling failure never costs a draft and a budget
denial never blocks a fetch.
"""

from __future__ import annotations

import datetime as dt
import logging
import sys

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from engine import db, schema
from engine.db import tx
from engine.platforms.instagram import InstagramClient

log = logging.getLogger("comments_job")

#: Instagram's documented timestamp form: 2017-08-31T19:16:02+0000 -- an offset
#: with no colon, which datetime.fromisoformat does not accept on every version
#: this runs on. Parse it explicitly rather than hoping.
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


def parse_timestamp(value: str) -> dt.datetime:
    return dt.datetime.strptime(value, _TIMESTAMP_FORMAT)


def fetch_for_channel(channel_id: str, *, transport=None) -> int:
    """Store any comment we have not seen. Returns how many were new."""
    client = InstagramClient.for_channel(channel_id, transport=transport)
    p, c = schema.publications, schema.instagram_comments

    with tx() as conn:
        publications = conn.execute(
            select(p.c.id, p.c.platform_video_id).where(
                p.c.channel_id == channel_id,
                p.c.platform == "instagram",
                p.c.state == "live",
                p.c.platform_video_id.isnot(None),
            )
        ).all()

    stored = 0
    for pub in publications:
        try:
            comments = client.list_comments(pub.platform_video_id)
        except Exception:  # noqa: BLE001 - one bad media must not end the run
            log.exception("listing comments failed for publication %s", pub.id)
            continue

        for comment in comments:
            comment_id = str(comment.get("id") or "")
            text = comment.get("text")
            timestamp = comment.get("timestamp")
            if not comment_id or text is None or not timestamp:
                log.warning("skipping malformed comment on publication %s", pub.id)
                continue
            try:
                with tx() as conn:
                    conn.execute(c.insert().values(
                        publication_id=pub.id,
                        platform_comment_id=comment_id,
                        # `username` is absent when the querying account owns
                        # the comment -- Meta returns `user` instead. A null
                        # author here is expected, not an error.
                        author_username=comment.get("username"),
                        text=text,
                        posted_at=parse_timestamp(timestamp),
                        state="fetched",
                    ))
                stored += 1
            except IntegrityError:
                # Already stored. Re-polling reads every comment every time;
                # the unique constraint is what makes that free.
                continue
    return stored


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        db.assert_schema_ready()
    except db.SchemaNotReady:
        log.exception("refusing to start comments job")
        return 1

    with tx() as conn:
        channel_ids = [
            row.id
            for row in conn.execute(
                select(schema.channels.c.id).where(schema.channels.c.status == "ready")
            ).all()
        ]

    total = 0
    for channel_id in channel_ids:
        try:
            total += fetch_for_channel(channel_id)
        except Exception:  # noqa: BLE001 - one bad channel must not end the run
            log.exception("comment fetch failed for channel %s", channel_id)

    log.info("comments job complete: %d new comment(s)", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
