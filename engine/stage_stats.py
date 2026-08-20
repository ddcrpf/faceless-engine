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

import datetime as dt
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from engine.states import GATES, TERMINAL, TRANSITIONS, State


def medians(rows: Iterable[tuple[str, int | None]]) -> dict[str, tuple[float, int]]:
    buckets: dict[str, list[int]] = {}
    for worker, duration_ms in rows:
        if duration_ms is None:  # nullable column in engine/schema.py -- skip, don't raise
            continue
        buckets.setdefault(worker, []).append(duration_ms)
    return {worker: (statistics.median(durations), len(durations))
            for worker, durations in buckets.items()}


Confidence = Literal["none", "low", "medium", "high"]
Health = Literal["blocked", "held", "waiting", "working", "idle"]


@dataclass(frozen=True)
class Estimate:
    seconds: float | None
    confidence: Confidence
    next_gate: str | None


def _happy_successor(state: State, *, gate3_required: bool) -> State | None:
    successors = TRANSITIONS[state] - {State.FAILED, State.KILLED}
    if state is State.RENDERING:
        return State.RENDER_REVIEW if gate3_required else State.SCHEDULED
    if len(successors) == 1:
        return next(iter(successors))
    return None


def _confidence(sample_count: int) -> Confidence:
    if sample_count == 0:
        return "none"
    if sample_count < 3:
        return "low"
    if sample_count < 10:
        return "medium"
    return "high"


def next_gate_estimate(
    state: str,
    stats: dict[str, tuple[float, int]],
    *,
    elapsed_s: float = 0.0,
    gate3_required: bool = True,
) -> Estimate:
    """Project successful-run medians until human intervention or completion."""
    current = State(state)
    total_ms = 0.0
    minimum_samples: int | None = None

    while current not in GATES and current not in TERMINAL and current is not State.PUBLISHED:
        stage = stats.get(current.value)
        if stage is None:
            return Estimate(seconds=None, confidence="none", next_gate=None)
        median_ms, samples = stage
        total_ms += median_ms
        minimum_samples = samples if minimum_samples is None else min(minimum_samples, samples)

        successor = _happy_successor(current, gate3_required=gate3_required)
        if successor is None:
            return Estimate(seconds=None, confidence="none", next_gate=None)
        current = successor

    next_gate = GATES.get(current)
    confidence = _confidence(minimum_samples or 0)
    if confidence == "none":
        return Estimate(seconds=None, confidence=confidence, next_gate=next_gate)
    return Estimate(
        seconds=max(0.0, total_ms / 1000 - elapsed_s),
        confidence=confidence,
        next_gate=next_gate,
    )


def classify(video_row) -> Health:
    """Return the operator-facing status, prioritising reasons over ETA."""
    if video_row.hold_reason:
        return "held"
    if video_row.attempts > 0 and video_row.last_error:
        return "blocked"

    state = State(video_row.state)
    if state in GATES:
        return "waiting"

    expires_at = video_row.lease_expires_at
    if expires_at is not None:
        now = dt.datetime.now(dt.timezone.utc)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
        if expires_at > now:
            return "working"
    return "idle"
