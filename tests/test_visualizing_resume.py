"""A retry must resume, and a gate decision must start over.

The first live visualize planned 13 shots, generated 4, and hit a rate limit.
Every retry deleted the shots, paid the planner again, and regenerated the same
images from scratch -- three attempts, no progress, and four orphaned images
left behind at ~5.5c each.

Resuming and re-planning are both correct, for different reasons. A retry is
finishing interrupted work. Gate 2.5's approve and Gate 3's re_visualize are
someone asking for different pictures. The discriminator is the gate, so the
gate is what clears the plan.
"""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy import select

from engine import pipeline, schema
from engine.states import State
from engine.workers import visualizing


def _shot(conn, video_id: str, idx: int, *, asset_id=None):
    conn.execute(schema.shots.insert().values(
        video_id=video_id, idx=idx, narration_start_s=idx, narration_end_s=idx + 1,
        intent="i", visual_prompt=f"prompt {idx}", motion="pan", asset_id=asset_id,
    ))


def _staged(tmp_db, channel, fake_llm):
    """A video in VISUALIZING with a voice asset and a half-finished plan."""
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid = conn.execute(select(v.c.id).limit(1)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="A script.",
            word_count=2, est_duration_s=2.0,
        ))
        conn.execute(schema.assets.insert().values(
            video_id=vid, kind="voice", uri="s3://b/voice.mp3", provider="elevenlabs",
            params={"word_timestamps": [{"word": "A", "start_s": 0.0, "end_s": 1.0}]},
        ))
        conn.execute(v.update().where(v.c.id == vid).values(
            state=State.VISUALIZING.value
        ))
        img = conn.execute(schema.assets.insert().values(
            video_id=vid, kind="image", uri="s3://b/shot_00.jpg", provider="replicate",
        )).inserted_primary_key[0]
        _shot(conn, vid, 0, asset_id=img)   # already generated and paid for
        _shot(conn, vid, 1)                 # still missing
        _shot(conn, vid, 2)                 # still missing
    return vid


def test_retry_generates_only_the_missing_images(tmp_db, channel, fake_llm):
    generated: list[str] = []

    def fake_image(prompt, negative, seed):
        generated.append(prompt)
        return b"jpeg"

    with patch.object(visualizing, "_generate_image", fake_image), \
         patch.object(visualizing.storage, "upload", lambda p, k: f"s3://b/{k}"), \
         patch.object(visualizing.renderer_mod, "get") as get_renderer:
        _staged(tmp_db, channel, fake_llm)
        pipeline.tick(limit=1)

        assert not get_renderer.return_value.plan_shots.called, (
            "re-planned an existing shot list, paying the planner again"
        )

    # More than one missing shot on purpose: with a single gap, "generates the
    # missing ones" and "generates only the last one" are indistinguishable,
    # and a mis-indented loop body passes.
    assert len(generated) == 2, "expected exactly the two shots with no asset"
    assert any("prompt 1" in g for g in generated)
    assert any("prompt 2" in g for g in generated)
    assert not any("prompt 0" in g for g in generated), "re-bought a paid image"


def test_re_visualize_clears_the_plan_so_it_is_rebuilt(tmp_db, channel, fake_llm):
    """Gate 3's re_visualize means 'different pictures', not 'carry on'."""
    vid = _staged(tmp_db, channel, fake_llm)
    with tmp_db.tx() as conn:
        conn.execute(schema.videos.update().where(schema.videos.c.id == vid).values(
            state=State.RENDER_REVIEW.value
        ))

    pipeline.gate_action(vid, "re_visualize")

    with tmp_db.tx() as conn:
        remaining = conn.execute(
            select(schema.shots.c.idx).where(schema.shots.c.video_id == vid)
        ).all()
    assert remaining == [], "old shots survived a deliberate re-visualize"
