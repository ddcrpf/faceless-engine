"""Gate 2 "request changes" must actually reach the model.

The chain has four links and three were broken:

  1. UI sent `request_changes`; the engine only maps `revise`  -> HTTP 400
  2. UI hardcoded `note: null`                                 -> nothing to send
  3. gate_action only persisted human_note when `edited_script`
     was also supplied                                        -> note dropped
  4. revise() read script_versions.human_note                  -> empty

The revision prompt then said "Change what the notes ask for and as little else
as possible" with an empty notes block, so the model re-rolled the script rather
than revising it. These tests cover links 3 and 4; the UI covers 1 and 2.
"""

from __future__ import annotations

from sqlalchemy import desc, select

from engine import pipeline, schema
from engine.states import State


def _video_at_gate2(tmp_db, channel, fake_llm) -> str:
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid = conn.execute(select(v.c.id).limit(1)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="The original script.",
            word_count=3, est_duration_s=1.0,
        ))
        conn.execute(v.update().where(v.c.id == vid).values(
            state=State.SCRIPT_REVIEW.value
        ))
    return vid


def test_note_without_edit_reaches_the_revision_prompt(tmp_db, channel, fake_llm):
    """Link 3+4: the common case -- ask for changes, don't touch the text."""
    vid = _video_at_gate2(tmp_db, channel, fake_llm)
    note = "The hook is too slow. Open on the discovery, not the background."

    pipeline.gate_action(vid, "revise", note=note)  # no edited_script

    with tmp_db.tx() as conn:
        assert pipeline.latest_revision_note(conn, vid) == note

    fake_llm.responses["Revise this narration"] = (
        '{"hook": "h", "beats": ["b"], "script": "The revised script."}'
    )
    pipeline.tick(limit=1)

    revise_calls = [
        c for c in fake_llm.calls if "Revise this narration" in c["prompt"]
    ]
    assert revise_calls, "revise worker never ran"
    assert note in revise_calls[0]["prompt"], "the editor's note never reached the model"


def test_note_with_edit_still_reaches_the_prompt(tmp_db, channel, fake_llm):
    """Link 3: the path that already worked must keep working."""
    vid = _video_at_gate2(tmp_db, channel, fake_llm)
    note = "Tighten the middle."

    pipeline.gate_action(vid, "revise", note=note, edited_script="My edited script.")

    with tmp_db.tx() as conn:
        assert pipeline.latest_revision_note(conn, vid) == note

    fake_llm.responses["Revise this narration"] = (
        '{"hook": "h", "beats": ["b"], "script": "Revised again."}'
    )
    pipeline.tick(limit=1)

    revise_calls = [c for c in fake_llm.calls if "Revise this narration" in c["prompt"]]
    assert note in revise_calls[0]["prompt"]
    # The edit itself is the corpus artifact and must be preserved verbatim.
    assert "My edited script." in revise_calls[0]["prompt"]


def test_revise_without_any_note_is_still_safe(tmp_db, channel, fake_llm):
    """No note is a legitimate (if unhelpful) input -- must not crash."""
    vid = _video_at_gate2(tmp_db, channel, fake_llm)
    pipeline.gate_action(vid, "revise")

    with tmp_db.tx() as conn:
        assert pipeline.latest_revision_note(conn, vid) == ""

    fake_llm.responses["Revise this narration"] = (
        '{"hook": "h", "beats": ["b"], "script": "Re-rolled."}'
    )
    pipeline.tick(limit=1)

    with tmp_db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == vid)
        ).scalar_one()
    assert state == State.FACT_CHECKING.value


def test_script_versions_stays_append_only(tmp_db, channel, fake_llm):
    """The note fix must not have written into the corpus.

    script_versions is append-only by design (DESIGN.md Part 3) -- it is the
    training corpus. Storing a bare note by UPDATE-ing the latest row would
    have been the obvious fix and the wrong one.
    """
    vid = _video_at_gate2(tmp_db, channel, fake_llm)
    sv = schema.script_versions

    with tmp_db.tx() as conn:
        before = conn.execute(
            select(sv.c.n, sv.c.body, sv.c.source).where(sv.c.video_id == vid)
            .order_by(desc(sv.c.n))
        ).all()

    pipeline.gate_action(vid, "revise", note="Change the ending.")

    with tmp_db.tx() as conn:
        after = conn.execute(
            select(sv.c.n, sv.c.body, sv.c.source).where(sv.c.video_id == vid)
            .order_by(desc(sv.c.n))
        ).all()

    assert after == before, "existing script versions must not be mutated"


def test_request_changes_is_not_a_valid_action(tmp_db, channel, fake_llm):
    """Link 1: the exact string the UI used to send.

    The engine's map only has `revise`, so this raised ValueError -> HTTP 400
    and the button did nothing at all.
    """
    import pytest

    vid = _video_at_gate2(tmp_db, channel, fake_llm)
    with pytest.raises(ValueError, match="request_changes"):
        pipeline.gate_action(vid, "request_changes", note="x")


# --------------------------------------------------------------------------
# Every button the UI shows must map to an action the engine accepts
# --------------------------------------------------------------------------


# What frontend/src/pages/Approvals.tsx sends, per gate. Three of these used to
# be wrong and each produced an HTTP 400 from a button that looked functional:
# Gate 2 "Request Changes" (sent request_changes), Gate 2 "Reject", Gate 3
# "Reject". Keep this in step with the UI.
UI_ACTIONS: dict[State, list[str]] = {
    State.TOPIC_PROPOSED: ["approve", "reject"],
    State.SCRIPT_REVIEW: ["approve", "revise"],
    State.VOICE_REVIEW: ["approve", "re_voice"],
    State.RENDER_REVIEW: ["approve", "re_voice", "re_visualize", "re_render"],
}


def test_every_ui_action_is_accepted_by_the_engine(tmp_db, channel, fake_llm):
    import pytest

    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid = conn.execute(select(v.c.id).limit(1)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="body",
            word_count=1, est_duration_s=1.0,
        ))

    for state, actions in UI_ACTIONS.items():
        for action in actions:
            with tmp_db.tx() as conn:
                conn.execute(v.update().where(v.c.id == vid).values(state=state.value))
            try:
                pipeline.gate_action(vid, action)
            except ValueError as exc:  # pragma: no cover - the failure we guard
                pytest.fail(f"UI sends {action!r} at {state.value}, engine rejects it: {exc}")
