"""Streamlit smoke tests.

These actually execute ui/app.py and click buttons, then assert the database
changed. A dashboard that renders but whose buttons don't work is the failure
mode worth catching, and it is invisible to unit tests.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from engine import pipeline, schema
from engine.states import State
from engine.workers import topics

pytest.importorskip("streamlit", reason="streamlit is an optional [prod] dep")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parent.parent / "ui" / "app.py")


def _count(state: State) -> int:
    with pipeline.tx() as conn:
        return conn.execute(
            select(func.count()).select_from(schema.videos)
            .where(schema.videos.c.state == state.value)
        ).scalar_one()


@pytest.fixture()
def seeded(channel, fake_llm, embed):
    """A board with work at both gates."""
    ch, _, _ = channel
    topics.propose_batch(ch, n=5, embed=embed)
    with pipeline.tx() as conn:
        ids = [r[0] for r in conn.execute(
            select(schema.videos.c.id).order_by(schema.videos.c.created_at).limit(2)
        ).all()]
    for vid in ids:
        pipeline.gate_action(vid, "approve")
    for _ in range(6):
        if pipeline.tick(limit=10) == 0:
            break
    assert _count(State.SCRIPT_REVIEW) == 2
    return ch


def test_app_renders_without_error(seeded):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception, at.exception
    assert len(at.tabs) == 6


def test_board_renders_a_metric_per_column(seeded):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert len(at.metric) >= 13
    assert any("⚑" in m.label for m in at.metric), "gate columns should be flagged"


def test_gate1_approve_button_moves_the_video(seeded):
    at = AppTest.from_file(APP, default_timeout=60).run()
    before = _count(State.TOPIC_PROPOSED)
    approve = [b for b in at.button if b.label == "Approve"]
    assert approve, "Gate 1 should render Approve buttons"
    approve[0].click().run()
    assert _count(State.TOPIC_PROPOSED) == before - 1


def test_gate2_shows_editor_and_factcheck(seeded):
    at = AppTest.from_file(APP, default_timeout=60).run()
    # one script editor per video awaiting Gate 2
    assert len(at.text_area) == 2
    # the canned fact-check has one unsupported claim -> an error banner
    assert any("unsupported" in e.value for e in at.error), \
        "blocking claims must be surfaced, not buried in an expander"


def test_gate2_edit_is_saved_as_a_new_version(seeded):
    at = AppTest.from_file(APP, default_timeout=60).run()

    # Match on widget key, not label -- Gate 1 and Gate 2 both render "Approve".
    # Gate 2 keys are s<id> for the editor and ga<id> for the approve button.
    editor = at.text_area[0]
    video_id = editor.key[1:]
    editor.set_value("EDITED AT THE GATE. " + "word " * 60).run()

    approve = next(b for b in at.button if b.key == f"ga{video_id}")
    approve.click().run()

    sv = schema.script_versions
    with pipeline.tx() as conn:
        edits = conn.execute(
            select(sv.c.source, sv.c.body).where(sv.c.source == "human_edit")
        ).all()
    assert edits, "a Gate 2 edit must be persisted as an append-only version"
    assert edits[0].body.startswith("EDITED AT THE GATE")


def test_ops_tab_lists_failures(channel, fake_llm, embed):
    ch, _, _ = channel
    topics.propose_batch(ch, n=1, embed=embed)
    with pipeline.tx() as conn:
        vid = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(schema.videos.update().where(schema.videos.c.id == vid).values(
            state=State.FAILED.value,
            state_before_failure=State.SCRIPTING.value,
            attempts=4, last_error="RuntimeError: provider 500",
        ))
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception, at.exception
    assert any("provider 500" in c.value for c in at.code)
