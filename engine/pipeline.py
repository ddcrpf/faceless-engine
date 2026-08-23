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
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import case, desc, func, or_, select

from engine import schema
from engine.db import is_postgres, tx
from engine.spend import DryRunViolation
from engine.states import (
    GATES,
    TERMINAL,
    WORK_CLASS_STATES,
    WORKER_STATES,
    State,
    WorkClass,
    assert_can,
)

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
BACKOFF_S = [60, 300, 1800, 7200]


@dataclass(frozen=True)
class WorkClaim:
    video_id: str
    state: State
    lease_token: str
    leased_by: str


class LeaseLost(RuntimeError):
    pass


class ChannelHoldRequired(RuntimeError):
    def __init__(self, channel_id: str, reason_code: str):
        if not reason_code.startswith(("budget.", "credential.", "publication.")):
            raise ValueError("channel hold reason must use an allowlisted prefix")
        self.channel_id = channel_id
        self.reason_code = reason_code
        super().__init__(f"channel {channel_id} requires hold: {reason_code}")


LEASE_TTL_S: dict[WorkClass, int] = {
    WorkClass.FAST: 300,
    WorkClass.MEDIA: 3600,
    WorkClass.RENDER: 3600,
    WorkClass.PUBLISH: 1800,
}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def work_class_for(state: State) -> WorkClass:
    for work_class, states in WORK_CLASS_STATES.items():
        if state in states:
            return work_class
    raise ValueError(f"no work class for {state.value}")


def lease_ttl_for(state: State) -> dt.timedelta:
    return dt.timedelta(seconds=LEASE_TTL_S[work_class_for(state)])


# --------------------------------------------------------------------------
# Transitions
# --------------------------------------------------------------------------


def transition(conn, subject: str | WorkClaim, dst: State, **fields) -> None:
    """Move a video to `dst`, enforcing the state machine.

    Guarded by a compare-and-set on the source state so two concurrent workers
    cannot both advance the same video.
    """
    v = schema.videos
    claim = subject if isinstance(subject, WorkClaim) else None
    video_id = claim.video_id if claim else subject
    row = conn.execute(
        select(v.c.state, v.c.lease_token).where(v.c.id == video_id)
    ).first()
    if row is None:
        raise LookupError(f"no video {video_id!r}")
    src = State(row.state)
    if claim and src is not claim.state:
        raise LeaseLost(f"lease lost for {video_id}")
    if not claim and row.lease_token is not None:
        raise LeaseLost(f"active lease prevents manual transition for {video_id}")
    assert_can(src, dst)

    values = {"state": dst.value, "updated_at": _now(), **fields}
    if dst is State.FAILED:
        values["state_before_failure"] = src.value
    elif src is State.FAILED:
        values["state_before_failure"] = None
    if dst is State.PUBLISHED and "published_at" not in values:
        values["published_at"] = _now()
    # Reaching a new state is progress, so the next state starts with a full
    # retry budget. Without this, attempts is a per-video-lifetime counter:
    # three transient scripting failures leave a video one publishing hiccup
    # away from a hard FAILED, days later and for an unrelated reason.
    if dst is not State.FAILED:
        values.setdefault("attempts", 0)
        values.setdefault("next_attempt_at", None)
    if claim or dst is not State.FAILED:
        values |= {
            "lease_token": None,
            "leased_by": None,
            "lease_expires_at": None,
            "attempt_started_at": None,
        }

    predicates = [v.c.id == video_id, v.c.state == src.value]
    if claim:
        predicates.append(v.c.lease_token == claim.lease_token)
    else:
        predicates.append(v.c.lease_token.is_(None))
    res = conn.execute(v.update().where(*predicates).values(**values))
    if res.rowcount != 1:
        if claim or row.lease_token is not None:
            raise LeaseLost(f"lease lost for {video_id}")
        raise RuntimeError(f"lost race transitioning {video_id} from {src.value}")


def fail(conn, claim: WorkClaim, error: str) -> None:
    """Record a worker failure. Must never raise.

    This runs inside tick()'s except handler. An exception escaping here takes
    the whole tick pass with it, so every path below is defensive: if the
    transition to FAILED turns out to be illegal we still write the backoff, so
    the row is never left untouched to be re-claimed immediately forever.

    `attempts` is *not* incremented here -- claim() already did it when the
    video was picked up, so a worker killed mid-flight still counts.
    """
    v = schema.videos
    video_id = claim.video_id
    row = conn.execute(
        select(v.c.attempts, v.c.state).where(
            v.c.id == video_id,
            v.c.state == claim.state.value,
            v.c.lease_token == claim.lease_token,
        )
    ).first()
    if row is None:
        raise LeaseLost(f"lease lost for {video_id}")
    attempts = int(row.attempts or 0)

    if attempts >= MAX_ATTEMPTS:
        transition(conn, claim, State.FAILED, attempts=attempts, last_error=error)
        return

    delay = BACKOFF_S[min(max(attempts - 1, 0), len(BACKOFF_S) - 1)]
    # Stay in place, retry later. FAILED is reserved for exhausted retries so the
    # ops view shows only things that actually need a human.
    result = conn.execute(
        v.update()
        .where(
            v.c.id == video_id,
            v.c.state == claim.state.value,
            v.c.lease_token == claim.lease_token,
        )
        .values(
            attempts=attempts,
            last_error=error,
            next_attempt_at=_now() + dt.timedelta(seconds=delay),
            lease_token=None,
            leased_by=None,
            lease_expires_at=None,
            attempt_started_at=None,
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {video_id}")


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


def latest_revision_note(conn, video_id: str) -> str:
    """What the editor last asked for, for the revise worker to act on.

    Two places carry it and both are legitimate:

      - script_versions.human_note, when the reviewer edited the script text.
      - review_events.note, when they asked for changes without editing.

    script_versions is append-only (it is the training corpus -- DESIGN.md
    Part 3), so a note that arrives without an edit cannot be written onto the
    existing version row. It lives in review_events instead, and this is the
    function that reunites the two.

    Without it, requesting changes without editing produced an empty `notes`
    in the revision prompt, and the model re-rolled the script instead of
    revising it.
    """
    sv, re_ = schema.script_versions, schema.review_events

    note = conn.execute(
        select(sv.c.human_note)
        .where(sv.c.video_id == video_id, sv.c.human_note.isnot(None))
        .order_by(desc(sv.c.n))
        .limit(1)
    ).scalar()
    if note:
        return note

    note = conn.execute(
        select(re_.c.note)
        .where(
            re_.c.video_id == video_id,
            re_.c.action == "revise",
            re_.c.note.isnot(None),
        )
        .order_by(desc(re_.c.id))
        .limit(1)
    ).scalar()
    return note or ""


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

        # Gate 1 approval is where a topic becomes a video that will cost
        # money. Every later gate is on work already paid for, and refusing
        # there would strand it.
        if dst is State.TOPIC_APPROVED:
            # Function-local: engine.budget imports engine.cost, which imports
            # engine.schema; a module-level import here would cycle with
            # modules that import pipeline.
            from engine import budget as budget_mod

            channel_id = conn.execute(
                select(v.c.channel_id).where(v.c.id == video_id)
            ).scalar_one()
            decision = budget_mod.may_start_work(conn, channel_id)
            if not decision.allowed:
                raise budget_mod.BudgetExceeded(decision)

        # A human edit at Gate 2 is a new immutable script version, and it is the
        # single most valuable artifact this system produces.
        if edited_script and src is State.SCRIPT_REVIEW:
            append_script_version(
                conn, video_id, body=edited_script, source="human_edit", human_note=note
            )

        # Asking for visuals is asking for a *new* plan -- at Gate 2.5 because
        # there is none yet, at Gate 3 because the reviewer wants different
        # pictures. Clearing here, rather than inside the worker, is what lets
        # a retry tell "finish the interrupted pass" apart from "start over":
        # shots that survive are progress, not leftovers.
        if dst is State.VISUALIZING:
            conn.execute(
                schema.shots.delete().where(schema.shots.c.video_id == video_id)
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

Worker = Callable[[WorkClaim], None]
_REGISTRY: dict[State, Worker] = {}


def worker(state: State):
    """Register the function responsible for advancing `state`."""
    def deco(fn: Worker) -> Worker:
        _REGISTRY[state] = fn
        return fn
    return deco


def validate_worker_registry() -> None:
    missing = sorted(state.value for state in WORKER_STATES if state not in _REGISTRY)
    extra = sorted(state.value for state in _REGISTRY if state not in WORKER_STATES)
    assigned = [state for states in WORK_CLASS_STATES.values() for state in states]
    duplicated = sorted(
        state.value for state in set(assigned) if assigned.count(state) != 1
    )
    if missing or extra or duplicated or set(assigned) != set(WORKER_STATES):
        raise RuntimeError(
            "invalid worker registry: "
            f"missing={missing}, extra={extra}, duplicated_classes={duplicated}"
        )


def refund_claim(conn, claim: WorkClaim) -> None:
    """Undo this claim when no work was actually attempted."""
    v = schema.videos
    result = conn.execute(
        v.update()
        .where(
            v.c.id == claim.video_id,
            v.c.state == claim.state.value,
            v.c.lease_token == claim.lease_token,
        )
        .values(
            attempts=case((v.c.attempts > 0, v.c.attempts - 1), else_=0),
            lease_token=None,
            leased_by=None,
            lease_expires_at=None,
            attempt_started_at=None,
        )
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {claim.video_id}")


def hold_claim(
    conn, claim: WorkClaim, *, channel_id: str, reason_code: str
) -> None:
    v = schema.videos
    result = conn.execute(
        v.update()
        .where(
            v.c.id == claim.video_id,
            v.c.channel_id == channel_id,
            v.c.state == claim.state.value,
            v.c.lease_token == claim.lease_token,
        )
        .values(
            attempts=case((v.c.attempts > 0, v.c.attempts - 1), else_=0),
            lease_token=None,
            leased_by=None,
            lease_expires_at=None,
            attempt_started_at=None,
            hold_reason=reason_code,
            held_at=_now(),
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {claim.video_id}")


def clear_channel_holds(conn, channel_id: str, reason_prefix: str) -> int:
    """Clear one class of administrative holds for exactly one channel."""
    result = conn.execute(
        schema.videos.update()
        .where(
            schema.videos.c.channel_id == channel_id,
            schema.videos.c.hold_reason.like(f"{reason_prefix}%"),
        )
        .values(hold_reason=None, held_at=None, updated_at=_now())
    )
    return result.rowcount


def renew_lease(conn, claim: WorkClaim) -> dt.datetime:
    expires_at = _now() + lease_ttl_for(claim.state)
    result = conn.execute(
        schema.videos.update()
        .where(
            schema.videos.c.id == claim.video_id,
            schema.videos.c.state == claim.state.value,
            schema.videos.c.lease_token == claim.lease_token,
        )
        .values(lease_expires_at=expires_at)
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {claim.video_id}")
    return expires_at


def _sweep_exhausted(conn) -> int:
    """Move videos that used up their attempts without ever reaching fail().

    A worker killed mid-flight (OOM, redeploy, SIGKILL) never runs fail(), so
    before attempts moved to claim() the row was returned untouched and
    re-claimed forever -- and every re-claim re-ran the paid API calls. Now the
    count survives the crash, and this sweep is what finally retires the row.
    """
    v = schema.videos
    stuck = conn.execute(
        select(v.c.id, v.c.state, v.c.lease_token, v.c.leased_by).where(
            v.c.state.in_([s.value for s in WORKER_STATES]),
            v.c.attempts >= MAX_ATTEMPTS,
            or_(v.c.lease_expires_at.is_(None), v.c.lease_expires_at <= _now()),
        )
    ).all()
    for row in stuck:
        video_id = row.id
        try:
            subject = (
                WorkClaim(video_id, State(row.state), row.lease_token, row.leased_by or "")
                if row.lease_token
                else video_id
            )
            transition(
                conn, subject, State.FAILED,
                last_error=f"gave up after {MAX_ATTEMPTS} attempts (worker did not complete)",
            )
        except Exception:
            log.exception("could not retire exhausted video %s", video_id)
    return len(stuck)


def _sweep_over_ceiling(conn) -> None:
    """Hold videos whose spend has passed the item ceiling.

    MAX_ATTEMPTS bounds how many times an item is retried; this bounds how much
    those retries may cost. A failing item that has already spent more than an
    item is worth stops being retried and waits for a human instead -- nothing
    is stranded, because an item that keeps failing was not going to finish.

    The insert-and-dedupe for the overrun row itself lives in
    `cost.detect_item_overrun`, not here -- two copies of that logic would
    drift. This sweep only decides which videos are over and stops them being
    claimed; `detect_item_overrun` is the single place that records why.
    """
    from engine import budget as budget_mod
    from engine import cost as cost_mod

    v, o = schema.videos, schema.budget_overruns
    candidates = conn.execute(
        select(v.c.id, v.c.channel_id, v.c.cost_cents).where(
            v.c.state.in_([s.value for s in WORKER_STATES]),
            v.c.hold_reason.is_(None),
            v.c.attempts > 0,
            or_(v.c.lease_expires_at.is_(None), v.c.lease_expires_at <= _now()),
            ~select(o.c.id)
            .where(
                o.c.video_id == v.c.id,
                o.c.kind == "item",
                o.c.acknowledged_at.isnot(None),
            )
            .exists(),
        )
    ).all()

    for row in candidates:
        limits = budget_mod.resolve_limits(conn, row.channel_id)
        if round(row.cost_cents or 0) < limits.item_cents:
            continue
        conn.execute(
            v.update().where(v.c.id == row.id).values(
                hold_reason=budget_mod.ITEM_OVERRUN, held_at=_now(),
                updated_at=_now(),
            )
        )
        cost_mod.detect_item_overrun(conn, channel_id=row.channel_id, video_id=row.id)


def claim(
    conn,
    limit: int = 5,
    *,
    leased_by: str,
    work_class: WorkClass | None = None,
) -> list[WorkClaim]:
    """Claimable work: worker states whose backoff has elapsed, on live channels.

    Increments `attempts` on everything it hands out. That is the whole point:
    the counter has to survive a process that dies before fail() runs, or a
    crash-looping worker re-spends on every tick with nothing recording it.

    The channels join is the per-channel kill switch. Only ``ready`` channels
    can produce work; draft, paused, and archived channels remain isolated.
    """
    _sweep_exhausted(conn)
    _sweep_over_ceiling(conn)

    v, c = schema.videos, schema.channels
    claimable_states = WORK_CLASS_STATES[work_class] if work_class else WORKER_STATES
    claimed_at = _now()
    stmt = (
        select(v.c.id, v.c.state)
        .select_from(v.join(c, v.c.channel_id == c.c.id))
        .where(
            v.c.state.in_([s.value for s in claimable_states]),
            or_(v.c.next_attempt_at.is_(None), v.c.next_attempt_at <= claimed_at),
            or_(v.c.lease_expires_at.is_(None), v.c.lease_expires_at <= claimed_at),
            v.c.hold_reason.is_(None),
            v.c.attempts < MAX_ATTEMPTS,
            c.c.status == "ready",
        )
        .order_by(v.c.updated_at)
        .limit(limit)
    )
    if is_postgres():
        stmt = stmt.with_for_update(skip_locked=True)
    claims: list[WorkClaim] = []
    for row in conn.execute(stmt).all():
        state = State(row.state)
        token = uuid4().hex
        result = conn.execute(
            v.update()
            .where(
                v.c.id == row.id,
                v.c.state == row.state,
                or_(
                    v.c.lease_expires_at.is_(None),
                    v.c.lease_expires_at <= claimed_at,
                ),
            )
            .values(
                attempts=v.c.attempts + 1,
                lease_token=token,
                leased_by=leased_by,
                lease_expires_at=claimed_at + lease_ttl_for(state),
                attempt_started_at=claimed_at,
            )
        )
        if result.rowcount == 1:
            claims.append(WorkClaim(row.id, state, token, leased_by))
    return claims


def tick(
    limit: int = 5,
    *,
    ticker_id: str = "inline",
    work_class: WorkClass | None = None,
) -> int:
    """One pass. Call from cron. Returns how many videos were advanced."""
    with tx() as conn:
        work = claim(conn, limit, leased_by=ticker_id, work_class=work_class)

    done = 0
    for work_claim in work:
        video_id, state = work_claim.video_id, work_claim.state
        fn = _REGISTRY.get(state)
        if fn is None:
            # WORKER_STATES membership is asserted against the registry in the
            # tests, so this should be unreachable; refund the attempt rather
            # than letting an unhandled state burn through its budget.
            log.error("no worker registered for %s (video %s)", state.value, video_id)
            with tx() as conn:
                refund_claim(conn, work_claim)
            continue
        t0 = time.monotonic()
        ok, err = True, None
        try:
            fn(work_claim)
            done += 1
        except DryRunViolation as exc:
            # Not a failure of this video -- the process simply is not
            # authorised to spend. Burning attempts here would march every
            # video to FAILED just for running a dry tick.
            ok, err = False, f"{type(exc).__name__}: {exc}"
            log.warning("skipping %s on %s: %s", state.value, video_id, exc)
            with tx() as conn:
                refund_claim(conn, work_claim)
        except ChannelHoldRequired as exc:
            ok, err = False, exc.reason_code
            log.warning(
                "holding %s on %s for %s",
                state.value,
                video_id,
                exc.reason_code,
            )
            try:
                with tx() as conn:
                    hold_claim(
                        conn,
                        work_claim,
                        channel_id=exc.channel_id,
                        reason_code=exc.reason_code,
                    )
            except LeaseLost as stale:
                err = f"{type(stale).__name__}: {stale}"
                log.warning("stale hold result on %s: %s", video_id, stale)
        except LeaseLost as exc:
            ok, err = False, f"{type(exc).__name__}: {exc}"
            log.warning("stale %s result on %s: %s", state.value, video_id, exc)
        except Exception as exc:  # noqa: BLE001 - workers call flaky external APIs
            ok, err = False, f"{type(exc).__name__}: {exc}"
            log.exception("worker %s failed on %s", state.value, video_id)
            with tx() as conn:
                fail(conn, work_claim, err)
        finally:
            with tx() as conn:
                conn.execute(
                    schema.worker_runs.insert().values(
                        worker=state.value,
                        video_id=video_id,
                        state=state.value,
                        lease_token=work_claim.lease_token,
                        leased_by=work_claim.leased_by,
                        ok=ok,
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
