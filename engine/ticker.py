"""Long-running tick loop, for container deployments.

On a plain VPS use cron instead (see README). This exists because containers
want a foreground process. Either way it's the same `pipeline.tick()`.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time

from engine import db, pipeline
from engine.renderers import ken_burns  # noqa: F401

# Importing these registers the workers with the tick loop.
from engine.workers import (  # noqa: F401
    factcheck,
    publishing,
    rendering,
    script,
    topics,
    visualizing,
    voicing,
)

log = logging.getLogger("ticker")
_stop = False


def _handle(signum, _frame):
    global _stop
    log.info("signal %s; finishing current pass then exiting", signum)
    _stop = True


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    interval = float(os.environ.get("TICK_INTERVAL_S", "60"))
    limit = int(os.environ.get("TICK_LIMIT", "5"))

    # Deliberately not create_all(): the schema belongs to Alembic. Racing the
    # migration from here would create tables Alembic believes it owns.
    try:
        db.assert_schema_ready()
    except db.SchemaNotReady:
        log.exception("refusing to start")
        return 1
    log.info("ticker up: every %ss, limit %s, db=%s", interval, limit, db.url())

    while not _stop:
        try:
            n = pipeline.tick(limit=limit)
            if n:
                log.info("advanced %d", n)
        except Exception:
            # Never die on a bad pass -- per-video failures are already recorded
            # on the row. This catch is for infrastructure blips (db restart).
            log.exception("tick pass failed")
        for _ in range(int(interval)):
            if _stop:
                break
            time.sleep(1)

    log.info("ticker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
