"""One-shot analytics collection, run from cron.

A job rather than a ticker work class: this is read-only, platform-paced work
with nothing to lease and no state machine to advance. It mirrors
engine/render_job.py, including the boot guards -- assert_schema_ready() is what
caught a missing migration on 2026-08-23 before it became a mystery failure.

Daily is the right cadence. The 24h horizon tolerates a day of slack, and
running hourly would multiply rate-limit consumption for numbers that move
slowly.
"""

from __future__ import annotations

import datetime as dt
import logging
import sys

from sqlalchemy import select

from engine import analytics, db, schema
from engine.db import tx
from engine.platforms.instagram import InstagramClient

log = logging.getLogger("metrics_job")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def collect_for_channel(channel_id: str, *, transport=None, now=None) -> int:
    """Collect every due horizon for this channel's live publications.

    Returns the number of snapshots written. One publication's failure is
    logged and skipped rather than abandoning the rest -- a single unavailable
    media id should not cost the whole run.
    """
    moment = now or _now()
    client = InstagramClient.for_channel(channel_id, transport=transport)
    p, m = schema.publications, schema.metric_snapshots

    with tx() as conn:
        publications = conn.execute(
            select(p.c.id, p.c.platform_video_id, p.c.published_at).where(
                p.c.channel_id == channel_id,
                p.c.platform == "instagram",
                p.c.state == "live",
                p.c.published_at.isnot(None),
            )
        ).all()

    written = 0
    for pub in publications:
        with tx() as conn:
            collected = {
                row.horizon
                for row in conn.execute(
                    select(m.c.horizon).where(m.c.publication_id == pub.id)
                ).all()
            }
        # SQLite drops tzinfo on round-trip even for DateTime(timezone=True);
        # Postgres does not, so this is a no-op there.
        published_at = pub.published_at
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=dt.timezone.utc)

        due = analytics.due_horizons(published_at, now=moment, collected=collected)
        if not due:
            continue

        try:
            payload = client.media_insights(
                pub.platform_video_id, metrics=analytics.instagram_metric_names()
            )
        except Exception:  # noqa: BLE001 - one bad publication must not end the run
            log.exception("insights failed for publication %s", pub.id)
            continue

        mapped = analytics.map_instagram_insights(payload)
        if not mapped:
            # An all-null row satisfies the unique constraint and would
            # permanently block the retry that collects the real numbers.
            log.warning("no usable metrics for publication %s; not writing", pub.id)
            continue

        with tx() as conn:
            for horizon in due:
                conn.execute(
                    m.insert().values(
                        publication_id=pub.id, horizon=horizon,
                        raw=payload, **mapped,
                    )
                )
                written += 1
    return written


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        db.assert_schema_ready()
    except db.SchemaNotReady:
        log.exception("refusing to start metrics job")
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
            total += collect_for_channel(channel_id)
        except Exception:  # noqa: BLE001 - one bad channel must not end the run
            log.exception("metrics collection failed for channel %s", channel_id)

    log.info("metrics job complete: %d snapshot(s) written", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
