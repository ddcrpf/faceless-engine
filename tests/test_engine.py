from __future__ import annotations

import pytest
from sqlalchemy import select

from engine import niche as niche_mod
from engine import pipeline, schema
from engine.states import (
    GATES,
    TERMINAL,
    WORK_CLASS_STATES,
    WORKER_STATES,
    IllegalTransition,
    State,
    WorkClass,
    can,
    reachable_from,
)
from engine.workers import factcheck, topics
from engine.workers import script as script_worker

# --------------------------------------------------------------------------
# State machine
# --------------------------------------------------------------------------

def test_every_state_has_a_transition_entry():
    from engine.states import TRANSITIONS
    assert set(TRANSITIONS) == set(State)


def test_terminal_states_are_sinks():
    from engine.states import TRANSITIONS
    for s in TERMINAL:
        assert TRANSITIONS[s] == frozenset(), s


def test_no_orphan_states():
    """Every state must be reachable from the pipeline entry point."""
    reach = reachable_from(State.TOPIC_PROPOSED) | {State.TOPIC_PROPOSED}
    assert set(State) - reach == set()


def test_published_is_reachable_and_takedown_exists():
    reach = reachable_from(State.TOPIC_PROPOSED)
    assert State.PUBLISHED in reach
    assert State.TAKEN_DOWN in reachable_from(State.PUBLISHED)


def test_illegal_transitions_rejected():
    assert not can(State.TOPIC_PROPOSED, State.PUBLISHED)
    assert not can(State.SCRIPT_REVIEW, State.RENDERING)
    assert can(State.SCRIPT_REVIEW, State.SCRIPT_REVISING)


def test_gate_states_are_not_worker_states():
    assert not (set(GATES) & WORKER_STATES)


def test_worker_classes_partition_every_worker_state_once():
    assigned = [state for states in WORK_CLASS_STATES.values() for state in states]
    assert set(assigned) == set(WORKER_STATES)
    assert len(assigned) == len(set(assigned))


def test_rendering_has_an_exclusive_work_class():
    assert WORK_CLASS_STATES[WorkClass.RENDER] == frozenset({State.RENDERING})
    assert State.RENDERING not in WORK_CLASS_STATES[WorkClass.MEDIA]


# --------------------------------------------------------------------------
# Niche config
# --------------------------------------------------------------------------

def test_config_loads_and_validates():
    cfg = niche_mod.load("history-animation")
    assert cfg.key == "history-animation"
    assert len(cfg.forms) >= 3
    assert cfg.renderer() == "ken_burns"
    # Armed deliberately: this niche backs a channel that publishes publicly.
    assert cfg.gate3_required is True


def test_hash_is_order_independent():
    a = {"b": 1, "a": {"y": 2, "x": 3}}
    b = {"a": {"x": 3, "y": 2}, "b": 1}
    assert niche_mod.canonical_hash(a) == niche_mod.canonical_hash(b)
    assert niche_mod.canonical_hash(a) != niche_mod.canonical_hash({"b": 2, "a": {}})


def test_config_rejects_too_few_forms():
    cfg = niche_mod.load("history-animation")
    bad = dict(cfg.raw, forms=cfg.forms[:2])
    with pytest.raises(niche_mod.ConfigError, match="anti-template"):
        niche_mod.validate(bad)


def test_snapshot_is_idempotent(channel):
    _, cfg, vid = channel
    assert niche_mod.snapshot(cfg) == vid
    with niche_mod.tx() as conn:
        n = conn.execute(select(schema.niche_config_versions.c.id)).all()
    assert len(n) == 1


def test_form_rotation_respects_cooldown(channel):
    _, cfg, _ = channel
    recent = ["object_as_lens", "counterfactual", "mystery_reveal", "ledger"]
    for _ in range(50):
        assert niche_mod.pick_form(cfg, recent) not in set(recent[:4])


# --------------------------------------------------------------------------
# Pipeline end to end (through Gate 2), no network
# --------------------------------------------------------------------------

def test_topic_batch_creates_gate1_work(channel, fake_llm, embed):
    ch, _, _ = channel
    batch = topics.propose_batch(ch, n=8, embed=embed)
    with pipeline.tx() as conn:
        rows = conn.execute(
            select(schema.videos.c.id, schema.videos.c.state,
                   schema.videos.c.form_key)
        ).all()
    assert len(rows) == 8
    assert {r.state for r in rows} == {State.TOPIC_PROPOSED.value}
    assert len({r.form_key for r in rows}) >= 3   # variety, not one shape
    assert batch.startswith("b_")


def test_dedupe_drops_already_covered_topics(channel, fake_llm, embed):
    """The canned LLM offers 20 distinct subjects. Draining them twice must not
    produce 40 videos -- you should never re-propose a topic you already have."""
    ch, _, _ = channel
    topics.propose_batch(ch, n=20, embed=embed)
    assert _count_videos() == 20
    topics.propose_batch(ch, n=20, embed=embed)   # same well, nothing new in it
    assert _count_videos() == 20

    with pipeline.tx() as conn:
        titles = [r[0] for r in conn.execute(select(schema.topics.c.title)).all()]
    assert len(titles) == len(set(titles))


def test_dedupe_is_off_without_an_embedder(channel, fake_llm):
    """Fails open: no embeddings provider means no dedupe, not a crash."""
    ch, _, _ = channel
    topics.propose_batch(ch, n=3)
    assert _count_videos() == 3


def test_full_run_to_gate2(channel, fake_llm, embed):
    ch, _, _ = channel
    topics.propose_batch(ch, n=3, embed=embed)
    vid = _first_video()

    pipeline.gate_action(vid, "approve", seconds=12)
    assert _state(vid) == State.TOPIC_APPROVED

    for _ in range(4):                     # topic_approved -> ... -> script_review
        pipeline.tick(limit=5)
        if _state(vid) == State.SCRIPT_REVIEW:
            break
    assert _state(vid) == State.SCRIPT_REVIEW

    sv = _latest_script(vid)
    assert sv.source == "ai_draft"
    assert sv.prompt_version_id is not None, "must be attributable to a prompt version"
    assert factcheck.blocking_count(sv.id) == 1   # the canned unsupported claim


def test_gate2_edit_creates_version_and_promotes_example(channel, fake_llm, embed):
    ch, cfg, _ = channel
    topics.propose_batch(ch, n=1, embed=embed)
    vid = _first_video()
    pipeline.gate_action(vid, "approve")
    for _ in range(4):
        pipeline.tick()
        if _state(vid) == State.SCRIPT_REVIEW:
            break

    pipeline.gate_action(vid, "approve", note="tightened the hook",
                         edited_script="MY EDIT. " + "word " * 100, seconds=400)
    assert _state(vid) == State.SCRIPT_APPROVED

    sv = _latest_script(vid)
    assert sv.source == "human_edit"
    assert sv.human_note == "tightened the hook"

    new_example = script_worker.promote_to_examples(vid)
    assert new_example is not None
    ex = schema.script_examples
    with pipeline.tx() as conn:
        row = conn.execute(select(ex).where(ex.c.id == new_example)).one()
    assert row.source == "promoted_from_gate2"
    assert row.form_key  # tagged so sampling can stay form-aware


def test_gate2_revise_loops_back_through_factcheck(channel, fake_llm, embed):
    ch, _, _ = channel
    topics.propose_batch(ch, n=1, embed=embed)
    vid = _first_video()
    pipeline.gate_action(vid, "approve")
    for _ in range(4):
        pipeline.tick()
        if _state(vid) == State.SCRIPT_REVIEW:
            break
    pipeline.gate_action(vid, "revise", note="too dry", edited_script="x " * 50)
    assert _state(vid) == State.SCRIPT_REVISING
    pipeline.tick()
    # A revision can introduce new claims, so it must be re-checked before it
    # can reach Gate 2 again. It must never skip straight to approved.
    assert _state(vid) == State.FACT_CHECKING.value
    assert _latest_script(vid).source == "ai_revision"


def test_review_events_capture_time_spent(channel, fake_llm, embed):
    ch, _, _ = channel
    topics.propose_batch(ch, n=1, embed=embed)
    vid = _first_video()
    pipeline.gate_action(vid, "approve", seconds=31)
    with pipeline.tx() as conn:
        row = conn.execute(select(schema.review_events)).one()
    assert row.gate == "gate1_topic" and row.seconds_spent == 31


def test_transition_guard_blocks_illegal_jump(channel, fake_llm, embed):
    ch, _, _ = channel
    topics.propose_batch(ch, n=1, embed=embed)
    vid = _first_video()
    with pytest.raises(IllegalTransition):
        with pipeline.tx() as conn:
            pipeline.transition(conn, vid, State.PUBLISHED)


def test_failure_retries_then_lands_in_failed(channel, fake_llm, embed, monkeypatch):
    ch, _, _ = channel
    topics.propose_batch(ch, n=1, embed=embed)
    vid = _first_video()
    pipeline.gate_action(vid, "approve")
    pipeline.tick()                       # -> scripting

    def boom(video_id, **kw):
        raise RuntimeError("provider 500")
    monkeypatch.setitem(pipeline._REGISTRY, State.SCRIPTING, boom)

    for _ in range(pipeline.MAX_ATTEMPTS):
        with pipeline.tx() as conn:       # clear backoff so the test is fast
            conn.execute(schema.videos.update().where(schema.videos.c.id == vid)
                         .values(next_attempt_at=None))
        pipeline.tick()

    assert _state(vid) == State.FAILED.value
    with pipeline.tx() as conn:
        row = conn.execute(select(schema.videos).where(schema.videos.c.id == vid)).one()
    assert row.state_before_failure == State.SCRIPTING.value
    assert "provider 500" in row.last_error

    with pipeline.tx() as conn:
        pipeline.retry(conn, vid)
    assert _state(vid) == State.SCRIPTING.value


def test_board_counts_all_states(channel, fake_llm, embed):
    ch, _, _ = channel
    topics.propose_batch(ch, n=4, embed=embed)
    b = pipeline.board()
    assert set(b) == {s.value for s in State}
    assert b[State.TOPIC_PROPOSED.value] == 4


def test_pausing_a_channel_stops_it_being_claimed(tmp_db, channel, fake_llm, embed):
    """Lifecycle status is the authoritative per-channel claim boundary."""
    ch, _, _ = channel
    topics.propose_batch(ch, n=2, embed=embed)
    with tmp_db.tx() as conn:
        for tid in [r[0] for r in conn.execute(select(schema.topics.c.id))]:
            vid = conn.execute(
                select(schema.videos.c.id).where(schema.videos.c.topic_id == tid)
            ).scalar_one()
            pipeline.transition(conn, vid, State.TOPIC_APPROVED)

    with tmp_db.tx() as conn:
        claims = pipeline.claim(
            conn, limit=10, leased_by="test"
        )
        assert claims, "active channel should yield work"
        for claim in claims:
            pipeline.refund_claim(conn, claim)

    with tmp_db.tx() as conn:
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == ch).values(
                status="paused", active=False
            )
        )
    with tmp_db.tx() as conn:
        assert pipeline.claim(
            conn, limit=10, leased_by="test"
        ) == [], "paused channel must yield nothing"

    with tmp_db.tx() as conn:
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == ch).values(
                status="ready", active=True
            )
        )
    with tmp_db.tx() as conn:
        assert pipeline.claim(
            conn, limit=10, leased_by="test"
        ), "reactivating must resume work"


# --------------------------------------------------------------------------

def _count_videos() -> int:
    with pipeline.tx() as conn:
        return len(conn.execute(select(schema.videos.c.id)).all())


def _first_video() -> str:
    with pipeline.tx() as conn:
        return conn.execute(
            select(schema.videos.c.id).order_by(schema.videos.c.created_at)
        ).first()[0]


def _state(vid: str) -> str:
    with pipeline.tx() as conn:
        return conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == vid)
        ).scalar_one()


def _latest_script(vid: str):
    sv = schema.script_versions
    with pipeline.tx() as conn:
        return conn.execute(
            select(sv).where(sv.c.video_id == vid).order_by(sv.c.n.desc()).limit(1)
        ).one()
