"""One-shot render worker for scheduled, burst-compute job runs."""

from __future__ import annotations

import logging
import socket
import sys
from uuid import uuid4

from engine import db, pipeline
from engine.renderers import ken_burns  # noqa: F401
from engine.states import WorkClass
from engine.workers import (  # noqa: F401
    factcheck,
    publishing,
    rendering,
    script,
    topics,
    visualizing,
    voicing,
)

log = logging.getLogger("render_job")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        pipeline.validate_worker_registry()
        db.assert_schema_ready()
    except (RuntimeError, db.SchemaNotReady):
        log.exception("refusing to start render job")
        return 1

    job_id = f"render-job-{socket.gethostname()}-{uuid4().hex[:8]}"
    try:
        advanced = pipeline.tick(
            limit=1,
            ticker_id=job_id,
            work_class=WorkClass.RENDER,
        )
    except Exception:
        log.exception("render job pass failed")
        return 1

    log.info("render job complete: advanced=%d", advanced)
    return 0


if __name__ == "__main__":
    sys.exit(main())
