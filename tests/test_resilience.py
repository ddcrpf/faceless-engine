"""The tick loop must not be able to wedge itself.

Each test here corresponds to a bug that halted the pipeline silently. They
exist because the failure mode in every case looked like an intermittent
infrastructure blip in the log, not like a stuck video.
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select

from engine import pipeline, schema, spend, ticker
from engine.states import (
    UNAUTOMATED_STATES,
    WORKER_STATES,
    State,
    WorkClass,
)


@pytest.fixture()
def registry_guard():
    """Restore the global worker registry after tests that stub it."""
    saved = dict(pipeline._REGISTRY)
    yield pipeline._REGISTRY
    pipeline._REGISTRY.clear()
    pipeline._REGISTRY.update(saved)


def _seed(tmp_db, channel, state: State, n: int = 1) -> list[str]:
    """Insert n videos parked directly in `state`."""
    ch_id, _, _ = channel
    ids = []
    with tmp_db.tx() as conn:
        for i in range(n):
            tid, vid = f"t-{state.value}-{i}", f"v-{state.value}-{i}"
            conn.execute(schema.topics.insert().values(
                id=tid, channel_id=ch_id, batch_id="b", title=f"T{i}",
                angle="a", form_key="f",
            ))
            conn.execute(schema.videos.insert().values(
                id=vid, channel_id=ch_id, topic_id=tid, state=state.value, form_key="f",
            ))
            ids.append(vid)
    return ids


def _state_of(tmp_db, vid: str) -> str:
    with tmp_db.tx() as conn:
        return conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == vid)
        ).scalar_one()


def _attempts_of(tmp_db, vid: str) -> int:
    with tmp_db.tx() as conn:
        return conn.execute(
            select(schema.videos.c.attempts).where(schema.videos.c.id == vid)
        ).scalar_one()


def _elapse_backoff(tmp_db) -> None:
    """Pretend the retry delay has passed, so the next tick re-claims."""
    with tmp_db.tx() as conn:
        conn.execute(schema.videos.update().values(next_attempt_at=None))


def test_video_schema_has_durable_lease_columns():
    names = set(schema.videos.c.keys())
    assert {
        "lease_token",
        "leased_by",
        "lease_expires_at",
        "attempt_started_at",
    } <= names


def test_worker_run_schema_records_lease_identity():
    assert {"state", "lease_token", "leased_by"} <= set(schema.worker_runs.c.keys())


def test_claim_persists_a_unique_lease(tmp_db, channel):
    vid = _seed(tmp_db, channel, State.VOICING)[0]
    with tmp_db.tx() as conn:
        claims = pipeline.claim(conn, limit=5, leased_by="ticker-a")

    assert len(claims) == 1
    claim = claims[0]
    assert claim.video_id == vid
    assert claim.state is State.VOICING
    assert claim.lease_token
    assert claim.leased_by == "ticker-a"

    with tmp_db.tx() as conn:
        row = conn.execute(
            select(
                schema.videos.c.lease_token,
                schema.videos.c.leased_by,
                schema.videos.c.lease_expires_at,
                schema.videos.c.attempt_started_at,
            ).where(schema.videos.c.id == vid)
        ).one()
    assert row.lease_token == claim.lease_token
    assert row.leased_by == "ticker-a"
    assert row.lease_expires_at is not None
    assert row.attempt_started_at is not None


def test_active_lease_is_not_claimed_twice(tmp_db, channel):
    _seed(tmp_db, channel, State.VOICING)
    with tmp_db.tx() as conn:
        first = pipeline.claim(conn, limit=5, leased_by="ticker-a")
    with tmp_db.tx() as conn:
        second = pipeline.claim(conn, limit=5, leased_by="ticker-b")
    assert len(first) == 1
    assert second == []


def test_claim_filters_by_work_class(tmp_db, channel):
    fast = _seed(tmp_db, channel, State.SCRIPTING)[0]
    _seed(tmp_db, channel, State.RENDERING)
    with tmp_db.tx() as conn:
        claims = pipeline.claim(
            conn,
            limit=5,
            leased_by="fast-1",
            work_class=WorkClass.FAST,
        )
    assert [claim.video_id for claim in claims] == [fast]


def _claim_one(tmp_db, vid: str, owner: str = "ticker-a") -> pipeline.WorkClaim:
    with tmp_db.tx() as conn:
        claims = pipeline.claim(conn, limit=10, leased_by=owner)
    return next(claim for claim in claims if claim.video_id == vid)


def test_claim_transition_requires_matching_lease(tmp_db, channel):
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    claim = _claim_one(tmp_db, vid)
    stale = pipeline.WorkClaim(vid, claim.state, "wrong-token", "ticker-b")

    with pytest.raises(pipeline.LeaseLost):
        with tmp_db.tx() as conn:
            pipeline.transition(conn, stale, State.SCRIPTING)

    with tmp_db.tx() as conn:
        pipeline.transition(conn, claim, State.SCRIPTING)
    assert _state_of(tmp_db, vid) == State.SCRIPTING.value


def test_successful_transition_clears_lease_and_attempt_metadata(tmp_db, channel):
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    claim = _claim_one(tmp_db, vid)
    with tmp_db.tx() as conn:
        pipeline.transition(conn, claim, State.SCRIPTING)
        row = conn.execute(select(schema.videos).where(schema.videos.c.id == vid)).one()
    assert row.attempts == 0
    assert row.lease_token is None
    assert row.leased_by is None
    assert row.lease_expires_at is None
    assert row.attempt_started_at is None


def test_stale_worker_cannot_fail_or_refund_new_owner(tmp_db, channel):
    vid = _seed(tmp_db, channel, State.VOICING)[0]
    first = _claim_one(tmp_db, vid, "ticker-a")
    with tmp_db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == vid)
            .values(lease_expires_at=pipeline._now() - dt.timedelta(seconds=1))
        )
    second = _claim_one(tmp_db, vid, "ticker-b")

    with pytest.raises(pipeline.LeaseLost):
        with tmp_db.tx() as conn:
            pipeline.fail(conn, first, "late failure")
    with pytest.raises(pipeline.LeaseLost):
        with tmp_db.tx() as conn:
            pipeline.refund_claim(conn, first)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.videos).where(schema.videos.c.id == vid)).one()
    assert row.lease_token == second.lease_token
    assert row.attempts == 2


def test_renew_lease_rejects_stale_token(tmp_db, channel):
    vid = _seed(tmp_db, channel, State.RENDERING)[0]
    claim = _claim_one(tmp_db, vid)
    stale = pipeline.WorkClaim(vid, claim.state, "wrong-token", "ticker-b")
    with pytest.raises(pipeline.LeaseLost):
        with tmp_db.tx() as conn:
            pipeline.renew_lease(conn, stale)


def test_manual_transition_cannot_overwrite_active_worker(tmp_db, channel):
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    _claim_one(tmp_db, vid)
    with pytest.raises(pipeline.LeaseLost):
        with tmp_db.tx() as conn:
            pipeline.transition(conn, vid, State.SCRIPTING)


def test_tick_passes_claim_to_worker(tmp_db, channel, registry_guard):
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    seen = []

    def worker_fn(claim):
        seen.append(claim)
        with tmp_db.tx() as conn:
            pipeline.transition(conn, claim, State.SCRIPTING)

    registry_guard[State.TOPIC_APPROVED] = worker_fn
    assert pipeline.tick(limit=5, ticker_id="ticker-a") == 1
    assert len(seen) == 1
    assert seen[0].video_id == vid
    assert seen[0].leased_by == "ticker-a"
    with tmp_db.tx() as conn:
        run = conn.execute(
            select(schema.worker_runs).where(schema.worker_runs.c.video_id == vid)
        ).one()
    assert run.state == State.TOPIC_APPROVED.value
    assert run.lease_token == seen[0].lease_token
    assert run.leased_by == "ticker-a"


def test_late_worker_completion_does_not_damage_new_claim(
    tmp_db, channel, registry_guard
):
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    first = _claim_one(tmp_db, vid, "ticker-a")
    with tmp_db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == vid)
            .values(lease_expires_at=pipeline._now() - dt.timedelta(seconds=1))
        )
    second = _claim_one(tmp_db, vid, "ticker-b")

    with pytest.raises(pipeline.LeaseLost):
        with tmp_db.tx() as conn:
            pipeline.transition(conn, first, State.SCRIPTING)

    with tmp_db.tx() as conn:
        pipeline.transition(conn, second, State.SCRIPTING)
    assert _state_of(tmp_db, vid) == State.SCRIPTING.value


def test_registry_validation_rejects_missing_worker(registry_guard):
    missing_state = next(iter(WORKER_STATES))
    registry_guard.pop(missing_state)
    with pytest.raises(RuntimeError, match=missing_state.value):
        pipeline.validate_worker_registry()


def test_work_class_parser_is_strict():
    assert ticker.parse_work_class("fast") is WorkClass.FAST
    assert ticker.parse_work_class("media") is WorkClass.MEDIA
    assert ticker.parse_work_class("publish") is WorkClass.PUBLISH
    assert ticker.parse_work_class("render") is WorkClass.RENDER
    assert ticker.parse_work_classes("all") == tuple(WorkClass)
    assert ticker.parse_work_classes("fast") == (WorkClass.FAST,)
    assert ticker.parse_work_classes("fast,media,publish") == (
        WorkClass.FAST,
        WorkClass.MEDIA,
        WorkClass.PUBLISH,
    )
    with pytest.raises(ValueError, match="duplicate"):
        ticker.parse_work_classes("fast,fast")
    with pytest.raises(ValueError, match="TICK_WORK_CLASS"):
        ticker.parse_work_classes("invalid")


def test_ticker_startup_log_does_not_expose_database_url(monkeypatch, caplog):
    monkeypatch.setenv("TICK_WORK_CLASS", "fast")
    monkeypatch.setattr(ticker, "_stop", True)
    monkeypatch.setattr(ticker.db, "assert_schema_ready", lambda: None)
    monkeypatch.setattr(
        ticker.db,
        "url",
        lambda: "postgresql://user:database-password@example.invalid/database",
    )
    monkeypatch.setattr(ticker.pipeline, "validate_worker_registry", lambda: None)

    with caplog.at_level("INFO", logger="ticker"):
        assert ticker.main() == 0

    assert "database-password" not in caplog.text


# --------------------------------------------------------------------------
# The registry invariant
# --------------------------------------------------------------------------


def test_every_worker_state_has_a_registered_worker():
    """A WORKER_STATE with no worker is re-claimed forever and blocks a slot.

    It never fails, never backs off, and sorts first by updated_at. Five of them
    and the pipeline stops entirely. This one-line assertion would have caught
    TAKEDOWN_REQUESTED sitting in WORKER_STATES with no worker.
    """
    from engine.renderers import ken_burns  # noqa: F401
    from engine.workers import (  # noqa: F401
        factcheck,
        publishing,
        rendering,
        script,
        topics,
        visualizing,
        voicing,
    )

    missing = sorted(s.value for s in WORKER_STATES if s not in pipeline._REGISTRY)
    assert not missing, f"WORKER_STATES with no registered worker: {missing}"


def test_unautomated_states_are_not_claimable():
    assert not (UNAUTOMATED_STATES & WORKER_STATES)


# --------------------------------------------------------------------------
# The wedge: fail() raising from inside tick()'s except handler
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "state", [State.TOPIC_APPROVED, State.SCRIPT_APPROVED, State.SCHEDULED]
)
def test_pass_through_states_can_fail_without_wedging(
    tmp_db, channel, registry_guard, state
):
    """These three had no FAILED edge while being worker states.

    fail() would raise IllegalTransition *from the except handler*, escaping
    tick() entirely: the rest of the pass was skipped, attempts never
    incremented, and updated_at never changed -- so the same row sorted first
    again next pass, forever.
    """
    vid = _seed(tmp_db, channel, state)[0]

    def boom(claim):
        raise RuntimeError("worker exploded")

    registry_guard[state] = boom

    for _ in range(pipeline.MAX_ATTEMPTS + 1):
        pipeline.tick(limit=5)  # must not raise
        _elapse_backoff(tmp_db)

    assert _state_of(tmp_db, vid) == State.FAILED.value


def test_a_failing_video_does_not_block_the_rest_of_the_pass(
    tmp_db, channel, registry_guard
):
    """The wedge's real damage: one bad row silently skipped every other video."""
    bad = _seed(tmp_db, channel, State.SCHEDULED)[0]
    good = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]

    def boom(video_id):
        raise RuntimeError("worker exploded")

    advanced = []

    def ok(claim):
        advanced.append(claim.video_id)
        with tmp_db.tx() as conn:
            pipeline.transition(conn, claim, State.SCRIPTING)

    registry_guard[State.SCHEDULED] = boom
    registry_guard[State.TOPIC_APPROVED] = ok

    pipeline.tick(limit=5)

    assert good in advanced, "healthy video was skipped because another failed"
    assert _state_of(tmp_db, good) == State.SCRIPTING.value
    assert _state_of(tmp_db, bad) == State.SCHEDULED.value  # backing off, not wedged


# --------------------------------------------------------------------------
# attempts survives a crash
# --------------------------------------------------------------------------


def test_attempts_increments_at_claim_not_at_failure(tmp_db, channel):
    """A process killed mid-worker never reaches fail().

    Before this, the row came back untouched and was re-claimed immediately --
    and each re-claim re-ran the paid API calls. A crash loop was a money loop.
    """
    vid = _seed(tmp_db, channel, State.VOICING)[0]
    assert _attempts_of(tmp_db, vid) == 0

    with tmp_db.tx() as conn:
        claimed = pipeline.claim(conn, limit=5, leased_by="test")
    assert vid in [claim.video_id for claim in claimed]
    # Simulate SIGKILL here: nothing else runs, no fail(), no transition.
    assert _attempts_of(tmp_db, vid) == 1, "crash must still cost an attempt"


def test_crash_looping_video_is_eventually_retired(tmp_db, channel):
    """Repeated claims with no completion must terminate, not spin forever."""
    vid = _seed(tmp_db, channel, State.VOICING)[0]

    for _ in range(pipeline.MAX_ATTEMPTS):
        with tmp_db.tx() as conn:
            pipeline.claim(conn, limit=5, leased_by="test")  # each one "crashes"
            conn.execute(
                schema.videos.update()
                .where(schema.videos.c.id == vid)
                .values(lease_expires_at=pipeline._now())
            )

    with tmp_db.tx() as conn:
        still_claimable = [
            claim.video_id
            for claim in pipeline.claim(conn, limit=5, leased_by="test")
        ]

    assert vid not in still_claimable
    assert _state_of(tmp_db, vid) == State.FAILED.value


def test_attempts_resets_on_progress(tmp_db, channel):
    """Retry budget is per-state, not per-video-lifetime.

    Otherwise three transient scripting failures leave a video one publishing
    hiccup from a hard FAILED, days later and for an unrelated reason.
    """
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    with tmp_db.tx() as conn:
        first = pipeline.claim(conn, limit=5, leased_by="test")[0]
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == first.video_id)
            .values(lease_expires_at=pipeline._now())
        )
        second = pipeline.claim(conn, limit=5, leased_by="test")[0]
    assert _attempts_of(tmp_db, vid) == 2

    with tmp_db.tx() as conn:
        pipeline.transition(conn, second, State.SCRIPTING)
    assert _attempts_of(tmp_db, vid) == 0, "reaching a new state resets the budget"


# --------------------------------------------------------------------------
# Dry-run must not consume the retry budget
# --------------------------------------------------------------------------


def test_dry_run_violation_does_not_burn_attempts(
    tmp_db, channel, registry_guard, monkeypatch
):
    """Running a dry tick must not march videos toward FAILED.

    The spend guard is not a failure of the video -- the process simply is not
    authorised to spend.
    """
    monkeypatch.delenv(spend.ENV_VAR, raising=False)
    vid = _seed(tmp_db, channel, State.VOICING)[0]

    def needs_money(video_id):
        spend.assert_live("elevenlabs")

    registry_guard[State.VOICING] = needs_money

    for _ in range(pipeline.MAX_ATTEMPTS * 2):
        pipeline.tick(limit=5)

    assert _attempts_of(tmp_db, vid) == 0
    assert _state_of(tmp_db, vid) == State.VOICING.value, "must stay put, not fail"


def test_channel_hold_does_not_consume_retry_attempt_or_leave_lease(
    tmp_db, channel, registry_guard
):
    vid = _seed(tmp_db, channel, State.PUBLISHING)[0]

    def needs_credentials(claim):
        raise pipeline.ChannelHoldRequired("ch1", "credential.identity_mismatch")

    registry_guard[State.PUBLISHING] = needs_credentials
    assert pipeline.tick(limit=1, ticker_id="publish-1") == 0

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.videos).where(schema.videos.c.id == vid)).one()
        assert pipeline.claim(conn, limit=1, leased_by="publish-2") == []
    assert row.attempts == 0
    assert row.hold_reason == "credential.identity_mismatch"
    assert row.held_at is not None
    assert row.lease_token is None
