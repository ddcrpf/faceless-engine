"""Long-running tick loop, for container deployments.

On a plain VPS use cron instead (see README). This exists because containers
want a foreground process. Either way it's the same `pipeline.tick()`.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import sys
import time
from uuid import uuid4

from engine import db, pipeline
from engine.renderers import ken_burns  # noqa: F401
from engine.states import WorkClass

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


def parse_work_class(raw: str) -> WorkClass:
    try:
        return WorkClass(raw)
    except ValueError as exc:
        allowed = ", ".join(item.value for item in WorkClass)
        raise ValueError(f"TICK_WORK_CLASS must be one of: {allowed}") from exc


def parse_work_classes(raw: str) -> tuple[WorkClass, ...]:
    if raw == "all":
        return tuple(WorkClass)
    values = [value.strip() for value in raw.split(",")]
    if not values or any(not value for value in values):
        raise ValueError("TICK_WORK_CLASS must not contain empty values")
    work_classes = tuple(parse_work_class(value) for value in values)
    if len(set(work_classes)) != len(work_classes):
        raise ValueError("TICK_WORK_CLASS contains a duplicate work class")
    return work_classes


def _class_limit(work_class: WorkClass, configured_limit: int) -> int:
    caps = {
        WorkClass.FAST: 5,
        WorkClass.MEDIA: 1,
        WorkClass.RENDER: 1,
        WorkClass.PUBLISH: 2,
    }
    return min(configured_limit, caps[work_class])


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
    ticker_id = os.environ.get("TICKER_ID") or f"{socket.gethostname()}-{uuid4().hex[:8]}"
    try:
        work_classes = parse_work_classes(os.environ["TICK_WORK_CLASS"])
        pipeline.validate_worker_registry()
    except (KeyError, ValueError, RuntimeError):
        log.exception("invalid ticker configuration")
        return 1

    # Deliberately not create_all(): the schema belongs to Alembic. Racing the
    # migration from here would create tables Alembic believes it owns.
    try:
        db.assert_schema_ready()
    except db.SchemaNotReady:
        log.exception("refusing to start")
        return 1
    log.info(
        "ticker up: id=%s classes=%s every %ss, limit %s",
        ticker_id,
        ",".join(work_class.value for work_class in work_classes),
        interval,
        limit,
    )

    while not _stop:
        try:
            n = sum(
                pipeline.tick(
                    limit=_class_limit(work_class, limit),
                    ticker_id=f"{ticker_id}-{work_class.value}",
                    work_class=work_class,
                )
                for work_class in work_classes
            )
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
