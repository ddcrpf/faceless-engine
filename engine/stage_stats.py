"""Per-worker duration statistics, computed offline.

Pure function over injected rows -- the database query stays in the caller.
This is what makes it testable without a DB.

Uses statistics.median, NOT SQL percentile_cont: the offline suite runs on
SQLite, which has no percentile_cont, and a statistic computed in SQL could
only be verified in production. This project's tests must run fully offline.

The caller is expected to select successful runs only, e.g.
`worker, duration_ms FROM worker_runs WHERE ok = true`. A failed run measures
how long something took to break, not how long it takes to work. That filter
belongs in the caller's query -- don't move it into this function, and don't
forget it when adding a caller.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable


def medians(rows: Iterable[tuple[str, int | None]]) -> dict[str, tuple[float, int]]:
    buckets: dict[str, list[int]] = {}
    for worker, duration_ms in rows:
        if duration_ms is None:  # nullable column in engine/schema.py -- skip, don't raise
            continue
        buckets.setdefault(worker, []).append(duration_ms)
    return {worker: (statistics.median(durations), len(durations))
            for worker, durations in buckets.items()}
