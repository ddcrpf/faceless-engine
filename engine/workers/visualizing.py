"""Visualizing worker — shot planning + Replicate/Flux image generation.

Uses the approved voice asset's word timestamps to time the shots, calls the
renderer's plan_shots() for visual descriptions, then generates one image per
shot via Replicate (Flux 1.1 Pro). Uploads each image, writes shots + asset rows.

REPLICATE_API_KEY env var required. Images are generated at 1080×1920 (9:16 portrait).
Cross-shot style consistency comes from the style_suffix in niche config +
a fixed per-video seed derived from video_id.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import time
from pathlib import Path

import requests
from sqlalchemy import desc, select

from engine import cost, profiles, schema, spend, storage
from engine import llm as llm_mod
from engine import production_authorization as authz
from engine import production_units as units
from engine import renderers as renderer_mod
from engine.briefs import estimate
from engine.briefs.estimate import IMAGE_CENTS_PER_IMAGE
from engine.db import tx
from engine.pipeline import WorkClaim, renew_lease, transition, worker
from engine.renderers.base import CaptionWord
from engine.states import State

log = logging.getLogger(__name__)

_REPLICATE_MODEL = "https://api.replicate.com/v1/models/black-forest-labs/flux-1.1-pro/predictions"
# Flux 1.1 Pro on Replicate: ~$0.055 per image. Defined in
# engine/briefs/estimate.py so the preview and the ledger share one number.
_REPLICATE_COST_PER_IMAGE = IMAGE_CENTS_PER_IMAGE


def _renew(claim: WorkClaim) -> None:
    with tx() as conn:
        renew_lease(conn, claim)


def _replicate_key() -> str:
    spend.assert_live("replicate")
    return os.environ["REPLICATE_API_KEY"]


def _video_seed(video_id: str) -> int:
    return int(hashlib.md5(video_id.encode()).hexdigest()[:8], 16)


#: Room for the "Shot NN: " label and separators the planner puts around each
#: segment of narration.
_SHOT_LABEL_BYTES = 24

#: Room for the planner's own framing around the template and the narration.
_PLANNER_MARGIN_BYTES = 512


def _bounded_shot_count(video_id: str, captions, cfg) -> int:
    """How many shots this narration may buy, refusing one that runs too long.

    The image count follows the narration's running time, and voice speed is
    configurable far enough that a script-length ceiling alone does not bound
    it. This is where that stops being true.
    """
    duration_s = captions[-1].end_s if captions else 0.0
    with authz.enforcing(video_id, stage="shot_plan"):
        units.enforce_narration_seconds(duration_s)
        planned = units.shot_count(duration_s, units.shots_per_minute(cfg.raw))
        units.enforce_shot_count(planned, units.enforced_shot_count(cfg.raw))
    return planned


def _enforce_planner_prompt(video_id: str, script: str, captions, cfg, planned: int) -> None:
    """Bound the planner's prompt without building it.

    `plan_shots` assembles the prompt itself, so the ceiling is applied to the
    pieces that go into it: the project's template, the style suffix, and the
    narration the captions carry.
    """
    template = (cfg["prompts"].get("shot_plan") or "") if cfg["prompts"] else ""
    suffix = (cfg["visual"] or {}).get("style_suffix", "") or ""
    narration_bytes = sum(len(word.word.encode("utf-8")) + 1 for word in captions)
    bound = (
        len(template.encode("utf-8"))
        + len(suffix.encode("utf-8"))
        + len(script.encode("utf-8"))
        + narration_bytes
        + _SHOT_LABEL_BYTES * planned
        + _PLANNER_MARGIN_BYTES
    )
    with authz.enforcing(video_id, stage="shot_plan"):
        units.enforce_byte_bound(
            bound, units.SHOT_PLAN_MAX_PROMPT_BYTES, unit="shot_plan_prompt_bytes"
        )


#: A rate limit is a wait, not a verdict. Bounded so a genuine outage still
#: fails the attempt rather than holding the lease open indefinitely.
IMAGE_ATTEMPTS = 5
IMAGE_BACKOFF_S = 20.0


def _post_prediction(prompt: str, seed: int):
    return requests.post(
        _REPLICATE_MODEL,
        headers={
            "Authorization": f"Bearer {_replicate_key()}",
            "Content-Type": "application/json",
            "Prefer": "wait",  # synchronous — wait for result instead of polling
        },
        json={
            "input": {
                "prompt": prompt,
                "aspect_ratio": "9:16",
                "seed": seed,
                "output_format": "jpg",
                "output_quality": 90,
            },
        },
        timeout=120,
    )


def _generate_image(prompt: str, negative: str, seed: int) -> bytes:
    for attempt in range(IMAGE_ATTEMPTS):
        resp = _post_prediction(prompt, seed)
        if resp.status_code != 429:
            break
        if attempt == IMAGE_ATTEMPTS - 1:
            break
        # Replicate throttles a burst of predictions. Retrying immediately
        # just trips it again, and failing the whole pass throws away every
        # image already paid for, because a retry re-plans from shot zero.
        log.warning("replicate rate limited; retry %d in %.0fs", attempt + 1,
                    IMAGE_BACKOFF_S * (attempt + 1))
        time.sleep(IMAGE_BACKOFF_S * (attempt + 1))
    resp.raise_for_status()
    data = resp.json()
    image_url = data["output"]
    img_resp = requests.get(image_url, timeout=60)
    img_resp.raise_for_status()
    return img_resp.content


@worker(State.VISUALIZING)
def visualize(claim: WorkClaim) -> None:
    video_id = claim.video_id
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

    cfg = profiles.resolve(video_id)

    # Reconstruct word timestamps from stored params
    word_ts = (voice_asset.params or {}).get("word_timestamps", [])
    captions = [
        CaptionWord(word=w["word"], start_s=w["start_s"], end_s=w["end_s"])
        for w in word_ts
    ]

    renderer = renderer_mod.get(cfg.renderer())
    seed = _video_seed(video_id)

    planned_shots = _bounded_shot_count(video_id, captions, cfg)
    shot_plan_ceiling = estimate.shot_plan_call_cents()

    # style dict passed to plan_shots includes everything the renderer needs
    style_cfg = {
        **cfg["visual"],
        **cfg["render"],
        "shot_plan_prompt": cfg["prompts"].get("shot_plan"),
        "video_seed": seed,
        "shot_plan_max_tokens": units.SHOT_PLAN_MAX_OUTPUT_TOKENS,
        "shot_plan_max_input_bytes": units.SHOT_PLAN_MAX_PROMPT_BYTES,
        "shot_plan_max_spend_cents": shot_plan_ceiling,
    }

    _renew(claim)

    # Shots already present mean an earlier pass was interrupted partway. The
    # gate clears them whenever someone actually wants different pictures, so
    # anything still here is work to finish, not to redo -- re-planning would
    # pay the planner again and throw away every image already bought.
    with tx() as conn:
        existing = conn.execute(
            select(schema.shots).where(schema.shots.c.video_id == video_id)
            .order_by(schema.shots.c.idx)
        ).all()
    if existing:
        log.info("resuming %s with %d planned shots", video_id, len(existing))
        _generate_missing(
            claim, existing, video_id=video_id, channel_id=row.channel_id,
            cfg=cfg, seed=seed,
        )
        with tx() as conn:
            transition(conn, claim, State.RENDERING)
        return

    _enforce_planner_prompt(video_id, script_row.body, captions, cfg, planned_shots)
    # Planning shots commits this pass to buying an image for each one, so the
    # images are weighed here rather than discovered to be unaffordable after
    # the planner has already been paid for.
    authz.authorize(
        video_id,
        stage="shot_plan",
        high_incremental_cents=shot_plan_ceiling,
        committed_cents=estimate.image_cents(planned_shots) or 0.0,
    )

    try:
        plan = renderer.plan_shots(script_row.body, captions, style_cfg)
    except llm_mod.IncompleteResponse as exc:
        # The planner bills through the renderer, so a plan that never arrives
        # would otherwise spend silently -- the shot_plan row below only runs
        # on the happy path.
        with tx() as conn:
            cost.record_completion(
                conn, channel_id=row.channel_id, video_id=video_id,
                kind="shot_plan", out=exc.completion,
                detail=f"{exc.completion.model} (incomplete)",
            )
        raise
    shots = plan.shots

    with tx() as conn:
        # Charged before the images, because it happens before them: a worker
        # that dies partway through still made this call.
        cost.record(
            conn, channel_id=row.channel_id, video_id=video_id,
            kind="shot_plan", provider="anthropic", cents=plan.cost_cents,
            detail=f"{len(shots)} shots",
            input_tokens=plan.input_tokens, output_tokens=plan.output_tokens,
            model=plan.model,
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

    _generate_missing(
        claim, shots, video_id=video_id, channel_id=row.channel_id,
        cfg=cfg, seed=seed,
    )

    with tx() as conn:
        transition(conn, claim, State.RENDERING)


def _generate_missing(claim, shots, *, video_id: str, channel_id: str, cfg, seed: int):
    """Generate an image for every shot that has none yet.

    Skipping shots that already carry an asset is what makes a retry cheap: an
    interrupted pass keeps the images it already bought instead of paying for
    them a second time.
    """
    visual_cfg = cfg["visual"]
    style_suffix = visual_cfg.get("style_suffix", "")
    negative = visual_cfg.get("negative", "")
    model_id = visual_cfg.get("model", "flux-1.1-pro")

    with authz.enforcing(video_id, stage="image"):
        units.enforce_shot_count(len(shots), units.enforced_shot_count(cfg.raw))

    pending = [shot for shot in shots if getattr(shot, "asset_id", None) is None]
    remaining = len(pending)

    for shot in pending:
        # Every image is its own purchase, so every image is its own decision.
        # The increment offered is the whole of what this pass still intends to
        # buy, which shrinks as images land: a pass that cannot finish inside
        # the authorization stops before the first image rather than partway
        # through a video nobody can use.
        authz.authorize(
            video_id,
            stage="image",
            high_incremental_cents=estimate.image_cents(remaining),
        )
        remaining -= 1

        _renew(claim)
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
                    provider="replicate",
                    model_id=model_id,
                    provider_ref=str(seed + shot.idx),
                    bytes=len(img_bytes),
                    cost_cents=_REPLICATE_COST_PER_IMAGE,
                    params={"shot_idx": shot.idx},
                )
            )
            conn.execute(
                schema.shots.update()
                .where(
                    schema.shots.c.video_id == video_id,
                    schema.shots.c.idx == shot.idx,
                )
                .values(asset_id=res.inserted_primary_key[0])
            )
            # Recorded per image, not once at the end: a worker that dies on
            # shot 8 of 11 has still spent for the first seven.
            cost.record(
                conn, channel_id=channel_id, video_id=video_id,
                kind="image", provider="replicate",
                cents=_REPLICATE_COST_PER_IMAGE, detail=f"shot {shot.idx}",
                model=model_id,
            )
