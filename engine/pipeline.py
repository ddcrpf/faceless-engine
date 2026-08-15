"""Transitions, work claiming, and the tick loop.

This is the whole orchestrator. At ~7 videos/week the pipeline handles roughly
two state transitions per hour; a state column plus a cron calling tick() is
not a compromise at that volume, it is the correct design. See DESIGN.md Part 2.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable

from sqlalchemy import and_, desc, func, or_, select

from engine import schema
from engine.db import is_postgres, tx
from engine.states import GATES, TERMINAL, WORKER_STATES, State, assert_can

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
BACKOFF_S = [60, 300, 1800, 7200]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# --------------------------------------------------------------------------
# Transitions
# --------------------------------------------------------------------------


def transition(conn, video_id: str, dst: State, **fields) -> None:
    """Move a video to `dst`, enforcing the state machine.

    Guarded by a compare-and-set on the source state so two concurrent workers
    cannot both advance the same video.
    """
    v = schema.videos
    row = conn.execute(select(v.c.state).where(v.c.id == video_id)).first()
    if row is None:
        raise LookupError(f"no video {video_id!r}")
    src = State(row[0])
    assert_can(src, dst)

    values = {"state": dst.value, "updated_at": _now(), **fields}
    if dst is State.FAILED:
        values["state_before_failure"] = src.value
    elif src is State.FAILED:
        values["state_before_failure"] = None
    if dst is State.PUBLISHED and "published_at" not in values:
        values["published_at"] = _now()

    res = conn.execute(
        v.update().where(and_(v.c.id == video_id, v.c.state == src.value)).values(**values)
    )
    if res.rowcount != 1:
        raise RuntimeError(f"lost race transitioning {video_id} from {src.value}")


def fail(conn, video_id: str, error: str) -> None:
    v = schema.videos
    row = conn.execute(
        select(v.c.attempts, v.c.state).where(v.c.id == video_id)
    ).first()
    attempts = int(row.attempts) + 1
    if attempts >= MAX_ATTEMPTS:
        transition(conn, video_id, State.FAILED, attempts=attempts, last_error=error)
        return
    delay = BACKOFF_S[min(attempts - 1, len(BACKOFF_S) - 1)]
    # Stay in place, retry later. FAILED is reserved for exhausted retries so the
    # ops view shows only things that actually need a human.
    conn.execute(
        v.update()
        .where(v.c.id == video_id)
        .values(
            attempts=attempts,
            last_error=error,
            next_attempt_at=_now() + dt.timedelta(seconds=delay),
            updated_at=_now(),
        )
    )


def retry(conn, video_id: str) -> None:
    """Push a FAILED video back to whatever it was doing."""
    v = schema.videos
    row = conn.execute(
        select(v.c.state, v.c.state_before_failure).where(v.c.id == video_id)
    ).first()
    if State(row.state) is not State.FAILED or not row.state_before_failure:
        raise ValueError("video is not in a retryable failed state")
    transition(
        conn,
        video_id,
        State(row.state_before_failure),
        attempts=0,
        next_attempt_at=None,
        last_error=None,
    )


# --------------------------------------------------------------------------
# Gate actions (called by the UI)
# --------------------------------------------------------------------------


def record_review(conn, *, gate: str, action: str, video_id=None, topic_id=None,
                  note=None, seconds=None, from_state=None, to_state=None) -> None:
    conn.execute(
        schema.review_events.insert().values(
            video_id=video_id, topic_id=topic_id, gate=gate, action=action,
            note=note, seconds_spent=seconds,
            from_state=from_state, to_state=to_state,
        )
    )


def gate_action(video_id: str, action: str, *, note: str | None = None,
                seconds: int | None = None, edited_script: str | None = None) -> State:
    """Single entry point for every human decision. Returns the new state."""
    v = schema.videos
    with tx() as conn:
        src = State(
            conn.execute(select(v.c.state).where(v.c.id == video_id)).scalar_one()
        )
        gate = GATES.get(src)
        if gate is None:
            raise ValueError(f"{src.value} is not a gate state")

        dst = {
            (State.TOPIC_PROPOSED, "approve"): State.TOPIC_APPROVED,
            (State.TOPIC_PROPOSED, "reject"): State.TOPIC_REJECTED,
            (State.SCRIPT_REVIEW, "approve"): State.SCRIPT_APPROVED,
            (State.SCRIPT_REVIEW, "revise"): State.SCRIPT_REVISING,
            (State.VOICE_REVIEW, "approve"): State.VISUALIZING,
            (State.VOICE_REVIEW, "re_voice"): State.VOICING,
            (State.RENDER_REVIEW, "approve"): State.SCHEDULED,
            (State.RENDER_REVIEW, "revise"): State.SCRIPT_REVISING,
            (State.RENDER_REVIEW, "re_render"): State.RENDERING,
            (State.RENDER_REVIEW, "re_visualize"): State.VISUALIZING,
            (State.RENDER_REVIEW, "re_voice"): State.VOICING,
        }.get((src, action))
        if dst is None:
            if action == "kill":
                dst = State.KILLED
            else:
                raise ValueError(f"action {action!r} invalid at {src.value}")

        # A human edit at Gate 2 is a new immutable script version, and it is the
        # single most valuable artifact this system produces.
        if edited_script and src is State.SCRIPT_REVIEW:
            append_script_version(
                conn, video_id, body=edited_script, source="human_edit", human_note=note
            )

        transition(conn, video_id, dst)
        record_review(conn, gate=gate, action=action, video_id=video_id, note=note,
                      seconds=seconds, from_state=src.value, to_state=dst.value)
    return dst


def append_script_version(conn, video_id: str, *, body: str, source: str, **fields) -> int:
    sv = schema.script_versions
    n = conn.execute(
        select(sv.c.n).where(sv.c.video_id == video_id).order_by(desc(sv.c.n)).limit(1)
    ).scalar()
    words = len(body.split())
    res = conn.execute(
        sv.insert().values(
            video_id=video_id, n=(n or 0) + 1, source=source, body=body,
            word_count=words, est_duration_s=round(words / 2.6, 1), **fields,
        )
    )
    return int(res.inserted_primary_key[0])


# --------------------------------------------------------------------------
# Work claiming + tick
# --------------------------------------------------------------------------

Worker = Callable[[str], None]
_REGISTRY: dict[State, Worker] = {}


def worker(state: State):
    """Register the function responsible for advancing `state`."""
    def deco(fn: Worker) -> Worker:
        _REGISTRY[state] = fn
        return fn
    return deco


def claim(conn, limit: int = 5) -> list[tuple[str, State]]:
    """Claimable work: worker states whose backoff has elapsed."""
    v = schema.videos
    stmt = (
        select(v.c.id, v.c.state)
        .where(
            v.c.state.in_([s.value for s in WORKER_STATES]),
            or_(v.c.next_attempt_at.is_(None), v.c.next_attempt_at <= _now()),
        )
        .order_by(v.c.updated_at)
        .limit(limit)
    )
    if is_postgres():
        stmt = stmt.with_for_update(skip_locked=True)
    return [(r.id, State(r.state)) for r in conn.execute(stmt).all()]


def tick(limit: int = 5) -> int:
    """One pass. Call from cron. Returns how many videos were advanced."""
    with tx() as conn:
        work = claim(conn, limit)

    done = 0
    for video_id, state in work:
        fn = _REGISTRY.get(state)
        if fn is None:
            log.warning("no worker registered for %s (video %s)", state.value, video_id)
            continue
        t0 = time.monotonic()
        ok, err = True, None
        try:
            fn(video_id)
            done += 1
        except Exception as exc:  # noqa: BLE001 - workers call flaky external APIs
            ok, err = False, f"{type(exc).__name__}: {exc}"
            log.exception("worker %s failed on %s", state.value, video_id)
            with tx() as conn:
                fail(conn, video_id, err)
        finally:
            with tx() as conn:
                conn.execute(
                    schema.worker_runs.insert().values(
                        worker=state.value, video_id=video_id, ok=ok,
                        duration_ms=int((time.monotonic() - t0) * 1000), error=err,
                    )
                )
    return done


def board() -> dict[str, int]:
    """Kanban counts. The dashboard is a GROUP BY -- that is the point."""
    v = schema.videos
    with tx() as conn:
        rows = conn.execute(
            select(v.c.state, func.count()).group_by(v.c.state)
        ).all()
    counts = {s.value: 0 for s in State}
    counts.update({r[0]: int(r[1]) for r in rows})
    return counts


def recent_form_keys(channel_id: str, n: int = 10) -> list[str]:
    """Most-recent-first form history, for the anti-template rotation."""
    v = schema.videos
    with tx() as conn:
        rows = conn.execute(
            select(v.c.form_key)
            .where(v.c.channel_id == channel_id, v.c.state.notin_([s.value for s in TERMINAL]))
            .order_by(desc(v.c.created_at))
            .limit(n)
        ).all()
    return [r[0] for r in rows]
