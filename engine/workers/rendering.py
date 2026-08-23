"""Rendering worker — assembles shots + voice into the final MP4.

Loads shots and assets from the DB, reconstructs the RenderRequest, hands it
to the configured Renderer (ken_burns for history-animation), uploads the
result, then transitions to render_review (if gate3_required) or scheduled.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from sqlalchemy import select

from engine import cost, schema, storage
from engine import niche as niche_mod
from engine import renderers as renderer_mod
from engine.db import tx
from engine.pipeline import WorkClaim, renew_lease, transition, worker
from engine.renderers.base import CaptionWord, RenderRequest, Shot
from engine.states import State


def _renew(claim: WorkClaim) -> None:
    with tx() as conn:
        renew_lease(conn, claim)



def _successor_state(cfg) -> State:
    """Where a finished render goes: Gate 3, or straight to publishing.

    Named rather than inlined because it is the branch that decides whether a
    human ever sees the video before it is public.
    """
    return State.RENDER_REVIEW if cfg.gate3_required else State.SCHEDULED


@worker(State.RENDERING)
def render(claim: WorkClaim) -> None:
    video_id = claim.video_id
    with tx() as conn:
        row = conn.execute(
            select(schema.videos.c.channel_id).where(schema.videos.c.id == video_id)
        ).one()

        voice_asset = conn.execute(
            select(schema.assets).where(
                schema.assets.c.video_id == video_id,
                schema.assets.c.kind == "voice",
            ).order_by(schema.assets.c.created_at.desc()).limit(1)
        ).one()

        shot_rows = conn.execute(
            select(schema.shots, schema.assets.c.uri.label("img_uri"))
            .outerjoin(
                schema.assets,
                (schema.assets.c.id == schema.shots.c.asset_id),
            )
            .where(schema.shots.c.video_id == video_id)
            .order_by(schema.shots.c.idx)
        ).all()

    cfg = niche_mod.for_channel(row.channel_id)

    captions = [
        CaptionWord(word=w["word"], start_s=w["start_s"], end_s=w["end_s"])
        for w in (voice_asset.params or {}).get("word_timestamps", [])
    ]

    shots = [
        Shot(
            idx=r.idx,
            intent=r.intent,
            narration_start_s=r.narration_start_s,
            narration_end_s=r.narration_end_s,
            visual_prompt=r.visual_prompt,
            motion=r.motion or {},
            asset_uri=r.img_uri,
        )
        for r in shot_rows
    ]

    render_cfg = cfg["render"]
    niche_dir = Path(__file__).resolve().parent.parent.parent / "niches" / cfg.key
    music_path = niche_dir / "assets" / "music.mp3"

    style = {
        **cfg["visual"],
        **render_cfg,
        "music_path": str(music_path) if music_path.exists() else None,
    }

    renderer = renderer_mod.get(cfg.renderer())

    with tempfile.TemporaryDirectory() as tmp_str:
        out_path = Path(tmp_str) / "render.mp4"
        req = RenderRequest(
            video_id=video_id,
            shots=shots,
            voice_uri=voice_asset.uri,
            captions=captions,
            style=style,
            out_path=out_path,
            width=int(render_cfg.get("width", 1080)),
            height=int(render_cfg.get("height", 1920)),
            fps=int(render_cfg.get("fps", 30)),
            on_progress=lambda: _renew(claim),
        )
        result = renderer.render(req)

        key = f"videos/{video_id}/render.mp4"
        uri = storage.upload(result.path, key)

    dst = _successor_state(cfg)

    with tx() as conn:
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id,
                kind="render",
                uri=uri,
                provider="ffmpeg",
                duration_s=result.duration_s,
                cost_cents=result.cost_cents,
            )
        )
        # Currently 0.0 -- ffmpeg runs on compute we already pay for, so there
        # is no marginal API charge. Recorded anyway so that if a renderer ever
        # does cost per-render (Remotion Lambda, a hosted encoder), it lands in
        # the ledger without anyone having to remember this line exists.
        cost.record(
            conn, channel_id=row.channel_id, video_id=video_id,
            kind="render", provider="ffmpeg", cents=result.cost_cents,
        )
        transition(conn, claim, dst)
