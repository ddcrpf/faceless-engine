"""The tick loop must not be able to wedge itself.

Each test here corresponds to a bug that halted the pipeline silently. They
exist because the failure mode in every case looked like an intermittent
infrastructure blip in the log, not like a stuck video.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from engine import pipeline, schema, spend
from engine.states import UNAUTOMATED_STATES, WORKER_STATES, State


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

    def boom(video_id):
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

    def ok(video_id):
        advanced.append(video_id)
        with tmp_db.tx() as conn:
            pipeline.transition(conn, video_id, State.SCRIPTING)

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
        claimed = pipeline.claim(conn, limit=5)
    assert vid in [c[0] for c in claimed]
    # Simulate SIGKILL here: nothing else runs, no fail(), no transition.
    assert _attempts_of(tmp_db, vid) == 1, "crash must still cost an attempt"


def test_crash_looping_video_is_eventually_retired(tmp_db, channel):
    """Repeated claims with no completion must terminate, not spin forever."""
    vid = _seed(tmp_db, channel, State.VOICING)[0]

    for _ in range(pipeline.MAX_ATTEMPTS):
        with tmp_db.tx() as conn:
            pipeline.claim(conn, limit=5)  # each one "crashes"

    with tmp_db.tx() as conn:
        still_claimable = [c[0] for c in pipeline.claim(conn, limit=5)]

    assert vid not in still_claimable
    assert _state_of(tmp_db, vid) == State.FAILED.value


def test_attempts_resets_on_progress(tmp_db, channel):
    """Retry budget is per-state, not per-video-lifetime.

    Otherwise three transient scripting failures leave a video one publishing
    hiccup from a hard FAILED, days later and for an unrelated reason.
    """
    vid = _seed(tmp_db, channel, State.TOPIC_APPROVED)[0]
    with tmp_db.tx() as conn:
        pipeline.claim(conn, limit=5)
        pipeline.claim(conn, limit=5)
    assert _attempts_of(tmp_db, vid) == 2

    with tmp_db.tx() as conn:
        pipeline.transition(conn, vid, State.SCRIPTING)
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
