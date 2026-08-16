"""Tests for the visualizing worker.

Mocks Replicate HTTP and the LLM shot-plan call. Verifies shots rows + image assets
are written and state advances to RENDERING.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from sqlalchemy import select

from engine import pipeline, schema
from engine.renderers import ken_burns  # noqa: F401  — registers renderer
from engine.states import State
from engine.workers import visualizing  # noqa: F401  — registers worker

_SHOT_PLAN_JSON = json.dumps({"shots": [
    {"intent": "bronze gears on velvet",
     "visual_prompt": "a bronze gear mechanism on dark velvet, ink-wash style"},
    {"intent": "ancient shipwreck",
     "visual_prompt": "a wooden shipwreck on a Mediterranean seabed, ink-wash style"},
]})

_REPLICATE_IMAGE_RESPONSE = {
    "output": "https://replicate.delivery/img.jpg"
}


def _seed_voice_asset(tmp_db, vid_id: str) -> None:
    """Write a minimal voice asset so the visualizing worker can load timestamps."""
    with tmp_db.tx() as conn:
        conn.execute(schema.assets.insert().values(
            video_id=vid_id,
            kind="voice",
            uri="s3://fake/voice.mp3",
            provider="elevenlabs",
            model_id="eleven_multilingual_v2",
            provider_ref="voice123",
            duration_s=5.0,
            bytes=1000,
            cost_cents=0.0,
            params={"word_timestamps": [
                {"word": "A", "start_s": 0.0, "end_s": 0.5},
                {"word": "hook.", "start_s": 0.5, "end_s": 1.0},
                {"word": "word", "start_s": 1.0, "end_s": 1.5},
                {"word": "word", "start_s": 1.5, "end_s": 2.0},
            ]},
        ))


def test_visualizing_writes_shots_and_image_assets(
    tmp_db, channel, fake_llm, fake_storage, monkeypatch
):

    ch_id, cfg, _ = channel
    from engine.workers import topics as topics_worker
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()

    # Seed script and voice asset
    with tmp_db.tx() as conn:
        conn.execute(schema.script_versions.insert().values(
            video_id=vid_id, n=1, source="ai_draft",
            body="A hook. word word word word word word word word word word.",
            word_count=12, est_duration_s=5.0,
        ))
    _seed_voice_asset(tmp_db, vid_id)

    # Force state to VISUALIZING
    with tmp_db.tx() as conn:
        conn.execute(v.update().where(v.c.id == vid_id).values(state="visualizing"))

    # Patch LLM for shot plan + Replicate for image generation
    fake_llm.responses["planning shots"] = _SHOT_PLAN_JSON
    fake_llm.responses["You are planning shots"] = _SHOT_PLAN_JSON

    monkeypatch.setenv("REPLICATE_API_KEY", "fake-replicate-key")
    # Live code path with a mocked transport -- must satisfy the spend guard.
    monkeypatch.setenv("ENGINE_LIVE", "1")
    renewed = []
    with (
        patch("engine.workers.visualizing.requests.post") as mock_replicate,
        patch("engine.workers.visualizing.requests.get") as mock_dl,
        patch(
            "engine.workers.visualizing.renew_lease",
            side_effect=lambda conn, claim: renewed.append(claim),
            create=True,
        ),
    ):
        mock_replicate.return_value.json.return_value = _REPLICATE_IMAGE_RESPONSE
        mock_replicate.return_value.raise_for_status = lambda: None
        mock_dl.return_value.content = b"fake-jpeg-bytes"
        mock_dl.return_value.raise_for_status = lambda: None

        n = pipeline.tick(limit=1)

    request_input = mock_replicate.call_args.kwargs["json"]["input"]
    assert request_input["aspect_ratio"] == "9:16"
    assert "width" not in request_input
    assert "height" not in request_input
    mock_dl.assert_called_with("https://replicate.delivery/img.jpg", timeout=60)

    assert n == 1

    with tmp_db.tx() as conn:
        state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
        img_assets = conn.execute(
            select(schema.assets.c.kind).where(
                schema.assets.c.video_id == vid_id,
                schema.assets.c.kind == "image",
            )
        ).fetchall()

    assert state == State.RENDERING.value
    assert len(img_assets) >= 1
    assert len(renewed) == len(img_assets) + 1
    assert len({claim.lease_token for claim in renewed}) == 1
