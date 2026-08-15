"""Visualizing worker — shot planning + FAL/Flux image generation.

Uses the approved voice asset's word timestamps to time the shots, calls the
renderer's plan_shots() for visual descriptions, then generates one image per
shot via FAL (Flux 1.1 Pro). Uploads each image, writes shots + asset rows.

FAL_KEY env var required. Images are generated at 1080×1920 (9:16 portrait).
Cross-shot style consistency comes from the style_suffix in niche config +
a fixed per-video seed derived from video_id.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import requests
from sqlalchemy import desc, select

from engine import niche as niche_mod
from engine import renderers as renderer_mod
from engine import schema, storage
from engine.db import tx
from engine.pipeline import transition, worker
from engine.renderers.base import CaptionWord
from engine.states import State

_FAL_BASE = "https://fal.run"
# Flux 1.1 Pro: ~$0.04 per image
_FAL_COST_PER_IMAGE = 4.0


def _fal_key() -> str:
    return os.environ["FAL_KEY"]


def _video_seed(video_id: str) -> int:
    return int(hashlib.md5(video_id.encode()).hexdigest()[:8], 16)


def _generate_image(prompt: str, negative: str, seed: int) -> bytes:
    resp = requests.post(
        f"{_FAL_BASE}/fal-ai/flux-pro/v1.1",
        headers={
            "Authorization": f"Key {_fal_key()}",
            "Content-Type": "application/json",
        },
        json={
            "prompt": prompt,
            "negative_prompt": negative,
            "image_size": {"width": 1080, "height": 1920},
            "num_images": 1,
            "seed": seed,
            "output_format": "jpeg",
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    # FAL returns a list of image objects with url field
    image_url = data["images"][0]["url"]
    img_resp = requests.get(image_url, timeout=60)
    img_resp.raise_for_status()
    return img_resp.content


@worker(State.VISUALIZING)
def visualize(video_id: str) -> None:
    v, sv = schema.videos, schema.script_versions
    with tx() as conn:
        row = conn.execute(select(v.c.channel_id).where(v.c.id == video_id)).one()
        script_row = conn.execute(
            select(sv.c.body).where(sv.c.video_id == video_id)
            .order_by(desc(sv.c.n)).limit(1)
        ).one()
        voice_asset = conn.execute(
            select(schema.assets.c.params).where(
                schema.assets.c.video_id == video_id,
                schema.assets.c.kind == "voice",
            ).order_by(desc(schema.assets.c.created_at)).limit(1)
        ).one()

    cfg = niche_mod.for_channel(row.channel_id)

    # Reconstruct word timestamps from stored params
    word_ts = (voice_asset.params or {}).get("word_timestamps", [])
    captions = [
        CaptionWord(word=w["word"], start_s=w["start_s"], end_s=w["end_s"])
        for w in word_ts
    ]

    renderer = renderer_mod.get(cfg.renderer())
    seed = _video_seed(video_id)

    # style dict passed to plan_shots includes everything the renderer needs
    style_cfg = {
        **cfg["visual"],
        **cfg["render"],
        "shot_plan_prompt": cfg["prompts"].get("shot_plan"),
        "video_seed": seed,
    }

    shots = renderer.plan_shots(script_row.body, captions, style_cfg)

    visual_cfg = cfg["visual"]
    style_suffix = visual_cfg.get("style_suffix", "")
    negative = visual_cfg.get("negative", "")

    total_cost = 0.0

    with tx() as conn:
        # Clear any existing shots from a re-visualize pass
        conn.execute(
            schema.shots.delete().where(schema.shots.c.video_id == video_id)
        )
        for shot in shots:
            conn.execute(
                schema.shots.insert().values(
                    video_id=video_id,
                    idx=shot.idx,
                    narration_start_s=shot.narration_start_s,
                    narration_end_s=shot.narration_end_s,
                    intent=shot.intent,
                    visual_prompt=shot.visual_prompt,
                    motion=shot.motion,
                )
            )

    # Generate images outside the transaction (slow network calls)
    for shot in shots:
        prompt = f"{shot.visual_prompt}. {style_suffix}".strip()
        img_bytes = _generate_image(prompt, negative, seed=seed + shot.idx)

        key = f"videos/{video_id}/shot_{shot.idx:02d}.jpg"
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            f.write(img_bytes)
            tmp = Path(f.name)
        try:
            uri = storage.upload(tmp, key)
        finally:
            tmp.unlink(missing_ok=True)

        with tx() as conn:
            res = conn.execute(
                schema.assets.insert().values(
                    video_id=video_id,
                    kind="image",
                    uri=uri,
                    provider="fal",
                    model_id=visual_cfg.get("model", "flux-1.1-pro"),
                    provider_ref=str(seed + shot.idx),
                    bytes=len(img_bytes),
                    cost_cents=_FAL_COST_PER_IMAGE,
                    params={"shot_idx": shot.idx},
                )
            )
            asset_id = res.inserted_primary_key[0]
            conn.execute(
                schema.shots.update()
                .where(
                    schema.shots.c.video_id == video_id,
                    schema.shots.c.idx == shot.idx,
                )
                .values(asset_id=asset_id)
            )
        total_cost += _FAL_COST_PER_IMAGE

    with tx() as conn:
        transition(conn, video_id, State.RENDERING)
