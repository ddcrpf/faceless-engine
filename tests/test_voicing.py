"""Tests for the voicing worker.

Drives via pipeline.tick() — the @worker registration and the VOICING->VOICE_REVIEW
transition guard are what need testing, not the ElevenLabs HTTP call itself.
"""

from __future__ import annotations

import base64
from unittest.mock import patch

from sqlalchemy import select

from engine import pipeline, schema
from engine.states import State

# Register all workers needed for pipeline.tick() to advance through scripting/factcheck
from engine.workers import (  # noqa: F401
    factcheck,
    script,
    topics,
    voicing,  # noqa: F401
)


def _fake_el_response(text: str) -> dict:
    """Minimal ElevenLabs with-timestamps response."""
    chars = list(text[:10])
    n = len(chars)
    starts = [i * 0.1 for i in range(n)]
    ends = [(i + 1) * 0.1 for i in range(n)]
    return {
        "audio_base64": base64.b64encode(b"fake-mp3-bytes").decode(),
        "alignment": {
            "characters": chars,
            "character_start_times_seconds": starts,
            "character_end_times_seconds": ends,
        },
    }


def _seed_video_at(tmp_db, channel, fake_llm, target_state: str) -> str:
    """Create a video and advance it to the given state."""
    ch_id, cfg, _ = channel
    topics.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).order_by(v.c.created_at).limit(1)).scalar_one()

    if target_state == "voice_review":
        return vid_id  # caller sets state manually

    pipeline.gate_action(vid_id, "approve")    # gate 1: topic_proposed -> topic_approved
    pipeline.tick(limit=10)                     # -> scripting -> fact_checking -> script_review
    pipeline.gate_action(vid_id, "approve")    # gate 2: script_review -> script_approved
    pipeline.tick(limit=1)                      # -> voicing (start_production)
    return vid_id


def test_voicing_worker_advances_to_voice_review(
    tmp_db, channel, fake_llm, fake_storage, monkeypatch
):
    ch_id = channel[0]
    topics.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).order_by(v.c.created_at).limit(1)).scalar_one()

    pipeline.gate_action(vid_id, "approve")    # gate 1
    for _ in range(6):  # topic_approved -> scripting -> fact_checking -> script_review
        pipeline.tick(limit=5)
        with tmp_db.tx() as conn:
            state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
        if state == State.SCRIPT_REVIEW.value:
            break

    assert state == State.SCRIPT_REVIEW.value, f"expected script_review, got {state}"

    pipeline.gate_action(vid_id, "approve")    # gate 2: -> script_approved
    pipeline.tick(limit=1)                      # start_production: -> voicing

    with tmp_db.tx() as conn:
        state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
    assert state == State.VOICING.value, f"expected voicing, got {state}"

    monkeypatch.setenv("ELEVENLABS_API_KEY", "fake-key")
    # This test drives the live code path with a mocked transport, so it has to
    # pass the spend guard the same way production does.
    monkeypatch.setenv("ENGINE_LIVE", "1")
    with patch("engine.workers.voicing.requests.post") as mock_post:
        mock_post.return_value.json.return_value = _fake_el_response("A hook. word.")
        mock_post.return_value.raise_for_status = lambda: None
        n = pipeline.tick(limit=1)

    assert n == 1
    with tmp_db.tx() as conn:
        state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
        asset = conn.execute(
            select(schema.assets.c.kind, schema.assets.c.params)
            .where(schema.assets.c.video_id == vid_id, schema.assets.c.kind == "voice")
        ).first()

    assert state == State.VOICE_REVIEW.value
    assert asset is not None
    assert "word_timestamps" in asset.params


def test_voice_review_gate_approve_advances_to_visualizing(tmp_db, channel, fake_llm):
    ch_id = channel[0]
    topics.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()

    with tmp_db.tx() as conn:
        conn.execute(v.update().where(v.c.id == vid_id).values(
            state=State.VOICE_REVIEW.value
        ))

    new_state = pipeline.gate_action(vid_id, "approve")
    assert new_state is State.VISUALIZING


def test_voice_review_gate_revoice_returns_to_voicing(tmp_db, channel, fake_llm):
    ch_id = channel[0]
    topics.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()

    with tmp_db.tx() as conn:
        conn.execute(v.update().where(v.c.id == vid_id).values(
            state=State.VOICE_REVIEW.value
        ))

    new_state = pipeline.gate_action(vid_id, "re_voice")
    assert new_state is State.VOICING
