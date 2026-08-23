"""Tests for the rendering worker.

Uses a tiny real ffmpeg call (ffmpeg is in the Dockerfile/dev environment).
Verifies a render asset row is written and state advances to the successor
the niche config selects -- Gate 3 when it is armed, straight to SCHEDULED
when it is not. Both branches are covered, so flipping the config is a
product decision rather than a test failure.
"""

from __future__ import annotations

import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from engine import pipeline, schema
from engine.renderers import ken_burns  # noqa: F401  — registers renderer
from engine.states import State, WorkClass
from engine.workers import rendering  # noqa: F401  — registers worker


def _tiny_jpeg(path: Path) -> None:
    """Write the smallest valid JPEG (1×1 white pixel)."""
    # Minimal valid JPEG bytes for a 1×1 white pixel
    data = bytes([
        0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x10, 0x4A, 0x46, 0x49, 0x46, 0x00, 0x01,
        0x01, 0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0xFF, 0xDB, 0x00, 0x43,
        0x00, 0x08, 0x06, 0x06, 0x07, 0x06, 0x05, 0x08, 0x07, 0x07, 0x07, 0x09,
        0x09, 0x08, 0x0A, 0x0C, 0x14, 0x0D, 0x0C, 0x0B, 0x0B, 0x0C, 0x19, 0x12,
        0x13, 0x0F, 0x14, 0x1D, 0x1A, 0x1F, 0x1E, 0x1D, 0x1A, 0x1C, 0x1C, 0x20,
        0x24, 0x2E, 0x27, 0x20, 0x22, 0x2C, 0x23, 0x1C, 0x1C, 0x28, 0x37, 0x29,
        0x2C, 0x30, 0x31, 0x34, 0x34, 0x34, 0x1F, 0x27, 0x39, 0x3D, 0x38, 0x32,
        0x3C, 0x2E, 0x33, 0x34, 0x32, 0xFF, 0xC0, 0x00, 0x0B, 0x08, 0x00, 0x01,
        0x00, 0x01, 0x01, 0x01, 0x11, 0x00, 0xFF, 0xC4, 0x00, 0x1F, 0x00, 0x00,
        0x01, 0x05, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08,
        0x09, 0x0A, 0x0B, 0xFF, 0xC4, 0x00, 0xB5, 0x10, 0x00, 0x02, 0x01, 0x03,
        0x03, 0x02, 0x04, 0x03, 0x05, 0x05, 0x04, 0x04, 0x00, 0x00, 0x01, 0x7D,
        0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06,
        0x13, 0x51, 0x61, 0x07, 0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08,
        0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0, 0x24, 0x33, 0x62, 0x72,
        0x82, 0x09, 0x0A, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
        0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A, 0x43, 0x44, 0x45,
        0x46, 0x47, 0x48, 0x49, 0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59,
        0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6A, 0x73, 0x74, 0x75,
        0x76, 0x77, 0x78, 0x79, 0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
        0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3,
        0xA4, 0xA5, 0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6,
        0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9,
        0xCA, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
        0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xF1, 0xF2, 0xF3, 0xF4,
        0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0xFA, 0xFF, 0xDA, 0x00, 0x08, 0x01, 0x01,
        0x00, 0x00, 0x3F, 0x00, 0xFB, 0xD7, 0xFF, 0xD9,
    ])
    path.write_bytes(data)


def _tiny_wav(path: Path, duration_s: float = 0.5) -> None:
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        frames = int(duration_s * 16000)
        wf.writeframes(b"\x00\x00" * frames)


@pytest.mark.skipif(
    __import__("shutil").which("ffmpeg") is None,
    reason="ffmpeg not available",
)
def test_rendering_worker_produces_render_asset(
    tmp_db, channel, fake_llm, fake_storage, tmp_path
):

    ch_id, cfg, _ = channel
    from engine.workers import topics as topics_worker
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()

    # Seed a script version
    with tmp_db.tx() as conn:
        conn.execute(schema.script_versions.insert().values(
            video_id=vid_id, n=1, source="ai_draft",
            body="A hook. word word.", word_count=5, est_duration_s=2.0,
        ))

    # Write tiny real files to FakeStorage
    voice_path = tmp_path / "voice.wav"
    img_path = tmp_path / "shot_00.jpg"
    _tiny_wav(voice_path, duration_s=0.5)
    _tiny_jpeg(img_path)

    voice_uri = fake_storage.upload(voice_path, f"videos/{vid_id}/voice.mp3")
    img_uri = fake_storage.upload(img_path, f"videos/{vid_id}/shot_00.jpg")

    with tmp_db.tx() as conn:
        conn.execute(schema.assets.insert().values(
            video_id=vid_id, kind="voice", uri=voice_uri,
            provider="elevenlabs", model_id="test", provider_ref="v1",
            duration_s=0.5, bytes=100, cost_cents=0.0,
            params={"word_timestamps": [
                {"word": "A", "start_s": 0.0, "end_s": 0.25},
                {"word": "hook.", "start_s": 0.25, "end_s": 0.5},
            ]},
        ))
        asset_res = conn.execute(schema.assets.insert().values(
            video_id=vid_id, kind="image", uri=img_uri,
            provider="fal", model_id="flux", provider_ref="1",
            bytes=len(img_path.read_bytes()), cost_cents=4.0, params={"shot_idx": 0},
        ))
        asset_id = asset_res.inserted_primary_key[0]
        conn.execute(schema.shots.insert().values(
            video_id=vid_id, idx=0, narration_start_s=0.0, narration_end_s=0.5,
            intent="test shot", visual_prompt="test", motion={}, asset_id=asset_id,
        ))
        conn.execute(v.update().where(v.c.id == vid_id).values(state="rendering"))

    renewed = []
    with (
        patch(
            "engine.workers.rendering.renew_lease",
            side_effect=lambda conn, claim: renewed.append(claim),
            create=True,
        ),
        patch("engine.renderers.ken_burns._run", wraps=ken_burns._run) as run_ffmpeg,
    ):
        assert pipeline.tick(limit=1, work_class=WorkClass.MEDIA) == 0
        n = pipeline.tick(limit=1, work_class=WorkClass.RENDER)
    assert n == 1

    clip_filter = run_ffmpeg.call_args_list[0].args[0][
        run_ffmpeg.call_args_list[0].args[0].index("-vf") + 1
    ]
    clip_command = run_ffmpeg.call_args_list[0].args[0]
    assert "scale=1080:1920:force_original_aspect_ratio=increase" in clip_filter
    assert "crop=1080:1920" in clip_filter
    assert "scale=4320:7680" not in clip_filter
    assert "zoompan" in clip_filter
    assert clip_command[clip_command.index("-preset") + 1] == "fast"
    assert clip_command[clip_command.index("-threads") + 1] == "1"

    with tmp_db.tx() as conn:
        state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
        render = conn.execute(
            select(schema.assets.c.kind).where(
                schema.assets.c.video_id == vid_id, schema.assets.c.kind == "render"
            )
        ).first()

    # gate3_required=true -> parks at Gate 3 for a human to watch the video
    assert state == State.RENDER_REVIEW.value
    assert render is not None
    assert len(renewed) >= 2
    assert len({claim.lease_token for claim in renewed}) == 1


def test_render_skips_gate3_when_the_niche_does_not_require_it(tmp_db, channel):
    """The unattended path still exists; it is now opt-in per niche.

    Covered explicitly because the live channel arming Gate 3 left this
    branch with no test at all, and it is the branch that publishes without
    a human ever seeing the video.
    """
    from engine.states import State as S
    from engine.workers.rendering import _successor_state

    class _Cfg:
        gate3_required = False

    assert _successor_state(_Cfg()) is S.SCHEDULED

    class _Armed:
        gate3_required = True

    assert _successor_state(_Armed()) is S.RENDER_REVIEW
