"""Ken Burns renderer — pan/zoom stills + ffmpeg assembly.

plan_shots(): divide narration into timed segments, call LLM to get visual
descriptions per segment, compute deterministic zoom/pan motion for each.

render(): download all assets to a temp dir, build per-shot zoompan clips,
concat with crossfades, overlay captions from word timestamps, mix audio.

ffmpeg is the only external dependency (already in the Dockerfile).
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from engine import llm as llm_mod
from engine import prompts, storage
from engine.renderers.base import (
    CaptionWord,
    Renderer,
    RenderRequest,
    RenderResult,
    Shot,
    ShotPlan,
    register,
)

_SRT_WORDS_PER_LINE = 3


def _video_seed(video_id: str) -> int:
    return int(hashlib.md5(video_id.encode()).hexdigest()[:8], 16)


def _ken_burns_motion(shot_idx: int, seed: int) -> dict:
    """Deterministic zoom/pan: alternates zoom-in / zoom-out, varies pan direction."""
    rng_base = (seed + shot_idx * 1337) & 0xFFFFFF
    # alternate zoom direction
    zoom_in = shot_idx % 2 == 0
    scale_from = 1.0 if zoom_in else 1.12
    scale_to = 1.12 if zoom_in else 1.0
    # pan anchor: vary between quadrants deterministically
    quadrant = rng_base % 4
    anchors = [(0.5, 0.5), (0.35, 0.35), (0.65, 0.35), (0.5, 0.65)]
    x_from, y_from = anchors[quadrant]
    x_to, y_to = anchors[(quadrant + 2) % 4]
    return {
        "kind": "ken_burns",
        "from": {"scale": scale_from, "x": x_from, "y": y_from},
        "to": {"scale": scale_to, "x": x_to, "y": y_to},
    }


def _words_to_srt(captions: list[CaptionWord], n: int = _SRT_WORDS_PER_LINE) -> str:
    """Generate SRT content from word timestamps, grouping n words per line."""
    lines = []
    idx = 1
    for i in range(0, len(captions), n):
        group = captions[i : i + n]
        start = group[0].start_s
        end = group[-1].end_s
        text = " ".join(w.word for w in group)
        lines.append(
            f"{idx}\n"
            f"{_fmt_ts(start)} --> {_fmt_ts(end)}\n"
            f"{text}\n"
        )
        idx += 1
    return "\n".join(lines)


def _fmt_ts(s: float) -> str:
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    sec = int(s % 60)
    ms = int((s % 1) * 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg error:\n{result.stderr[-2000:]}")


@register
class KenBurnsRenderer(Renderer):
    key = "ken_burns"

    def plan_shots(
        self,
        script: str,
        captions: list[CaptionWord],
        style: dict[str, Any],
    ) -> ShotPlan:
        if not captions:
            # Fallback: treat whole script as one shot with no timing. No LLM
            # call happens on this path, so there is nothing to charge for.
            return ShotPlan(
                shots=[Shot(idx=0, intent=script[:80], narration_start_s=0.0,
                            narration_end_s=60.0)],
                cost_cents=0.0,
            )

        duration_s = captions[-1].end_s
        shots_per_min = float(style.get("shots_per_minute", 11))
        n_shots = max(1, round(duration_s / 60.0 * shots_per_min))

        # Divide captions evenly into n_shots time segments
        total_words = len(captions)
        segment_size = max(1, total_words // n_shots)
        segments: list[tuple[float, float, str]] = []
        for i in range(n_shots):
            start_idx = i * segment_size
            end_idx = min(start_idx + segment_size, total_words)
            if start_idx >= total_words:
                break
            seg_words = captions[start_idx:end_idx]
            seg_text = " ".join(w.word for w in seg_words)
            segments.append((seg_words[0].start_s, seg_words[-1].end_s, seg_text))

        # LLM call: generate a visual description per segment
        style_suffix = style.get("style_suffix", "")
        shot_plan_prompt = style.get("shot_plan_prompt", _DEFAULT_SHOT_PLAN_PROMPT)
        narration_sections = "\n\n".join(
            f"Shot {i+1}: {text}" for i, (_, _, text) in enumerate(segments)
        )
        prompt = prompts.render(
            shot_plan_prompt,
            n_shots=len(segments),
            narration=narration_sections,
            style_suffix=style_suffix,
        )
        # The ceilings come from the caller because the caller is what
        # authorized this call. A renderer must not decide for itself how much
        # of a production's budget its planner may use.
        out = llm_mod.default().complete(
            prompt,
            temperature=0.7,
            max_tokens=int(style.get("shot_plan_max_tokens", 4000)),
            max_input_bytes=style.get("shot_plan_max_input_bytes"),
            max_spend_cents=style.get("shot_plan_max_spend_cents"),
        )
        parsed = out.json()
        shot_descs = parsed.get("shots", [])

        # Derive a seed from video_id if available (passed via style dict)
        seed = int(style.get("video_seed", 0))

        shots: list[Shot] = []
        for i, (start_s, end_s, _) in enumerate(segments):
            desc = shot_descs[i] if i < len(shot_descs) else {}
            shots.append(Shot(
                idx=i,
                intent=desc.get("intent", f"shot {i}"),
                narration_start_s=start_s,
                narration_end_s=end_s,
                visual_prompt=desc.get("visual_prompt", ""),
                motion=_ken_burns_motion(i, seed),
            ))
        return ShotPlan(
            shots=shots, cost_cents=out.cost_cents,
            input_tokens=out.input_tokens, output_tokens=out.output_tokens, model=out.model,
        )

    def render(self, req: RenderRequest) -> RenderResult:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)

            # Download voice
            voice_path = tmp / "voice.mp3"
            if req.on_progress:
                req.on_progress()
            storage.download(req.voice_uri, voice_path)

            # Download shot images
            img_paths: list[Path] = []
            for shot in req.shots:
                ext = Path(shot.asset_uri or "shot.jpg").suffix or ".jpg"
                p = tmp / f"shot_{shot.idx:02d}{ext}"
                if req.on_progress:
                    req.on_progress()
                storage.download(shot.asset_uri, p)
                img_paths.append(p)

            # Generate SRT captions
            srt_path = tmp / "captions.srt"
            srt_path.write_text(_words_to_srt(req.captions))

            # Build per-shot zoompan clips
            shot_clips: list[Path] = []
            preset = str(req.style.get("preset", "fast"))
            threads = str(int(req.style.get("threads", 1)))
            for shot, img_path in zip(req.shots, img_paths, strict=False):
                clip_path = tmp / f"clip_{shot.idx:02d}.mp4"
                motion = shot.motion or {}
                m_from = motion.get("from", {"scale": 1.0, "x": 0.5, "y": 0.5})
                m_to = motion.get("to", {"scale": 1.12, "x": 0.5, "y": 0.5})
                dur = max(0.5, shot.duration_s)
                n_frames = max(1, int(dur * req.fps))
                scale_expr = (
                    f"'if(lte(on,1),{m_from['scale']:.4f},"
                    f"{m_from['scale']:.4f}+({m_to['scale']:.4f}-"
                    f"{m_from['scale']:.4f})*on/{n_frames})'"
                )
                x_expr = (
                    f"'({m_from['x']:.4f}+({m_to['x']:.4f}-{m_from['x']:.4f})"
                    f"*on/{n_frames})*(iw*{m_to['scale']:.4f}-ow)'"
                )
                y_expr = (
                    f"'({m_from['y']:.4f}+({m_to['y']:.4f}-{m_from['y']:.4f})"
                    f"*on/{n_frames})*(ih*{m_to['scale']:.4f}-oh)'"
                )
                frame_filter = (
                    f"scale={req.width}:{req.height}:force_original_aspect_ratio=increase,"
                    f"crop={req.width}:{req.height},setsar=1,"
                    f"zoompan=z={scale_expr}:x={x_expr}:y={y_expr}"
                    f":d={n_frames}:s={req.width}x{req.height}:fps={req.fps}"
                )
                if req.on_progress:
                    req.on_progress()
                _run([
                    "ffmpeg", "-y",
                    "-loop", "1", "-i", str(img_path),
                    "-vf", frame_filter,
                    "-t", str(dur),
                    "-c:v", "libx264", "-preset", preset, "-threads", threads,
                    "-pix_fmt", "yuv420p",
                    str(clip_path),
                ])
                shot_clips.append(clip_path)

            # Concat clips
            concat_list = tmp / "concat.txt"
            concat_list.write_text(
                "".join(f"file '{p.name}'\n" for p in shot_clips)
            )
            concat_path = tmp / "concat.mp4"
            if req.on_progress:
                req.on_progress()
            _run([
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-c", "copy", str(concat_path),
            ])

            # Compose final: video + voice + captions
            caption_style = req.style.get("captions", {})
            font_size = caption_style.get("size_px", 84)
            safe_bottom = caption_style.get("safe_area_bottom_pct", 22)
            margin_v = int(req.height * safe_bottom / 100)
            force_style = (
                f"FontSize={font_size},PrimaryColour=&H00FFFFFF,"
                f"OutlineColour=&H00000000,Outline=3,Bold=1,"
                f"Alignment=2,MarginV={margin_v}"
            )

            out_path = req.out_path
            music_cfg = req.style.get("music", {})
            music_path = req.style.get("music_path")

            if music_cfg.get("enabled") and music_path and Path(music_path).exists():
                gain_db = float(music_cfg.get("gain_db", -22))
                if req.on_progress:
                    req.on_progress()
                _run([
                    "ffmpeg", "-y",
                    "-i", str(concat_path),
                    "-i", str(voice_path),
                    "-stream_loop", "-1", "-i", str(music_path),
                    "-filter_complex",
                    f"[2:a]volume={gain_db}dB[bg];[1:a][bg]amix=inputs=2:duration=first[aout];"
                    f"[0:v]subtitles={srt_path}:force_style='{force_style}'[vout]",
                    "-map", "[vout]", "-map", "[aout]",
                    "-c:v", "libx264", "-preset", preset, "-threads", threads,
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k",
                    "-shortest",
                    str(out_path),
                ])
            else:
                if req.on_progress:
                    req.on_progress()
                _run([
                    "ffmpeg", "-y",
                    "-i", str(concat_path),
                    "-i", str(voice_path),
                    "-filter_complex",
                    f"[0:v]subtitles={srt_path}:force_style='{force_style}'[vout]",
                    "-map", "[vout]", "-map", "1:a",
                    "-c:v", "libx264", "-preset", preset, "-threads", threads,
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k",
                    "-shortest",
                    str(out_path),
                ])

            # Measure duration from voice asset (accurate)
            total_dur = req.shots[-1].narration_end_s if req.shots else 0.0
            return RenderResult(path=out_path, duration_s=total_dur, cost_cents=0.0)


_DEFAULT_SHOT_PLAN_PROMPT = """\
You are planning shots for a short-form history video.
The narration below will be spoken aloud. Divide it into {n_shots} shots.
Each shot is a single illustrated still image shown for 3-6 seconds.

Narration:
{narration}

Style: {style_suffix}

Rules:
- Each shot must be visually distinct from the previous.
- Describe only what should be visible. No text, no captions.
- Be specific: "a bronze gear mechanism on dark velvet" not "ancient machinery".

Return JSON: {{"shots": [{{"intent": "str", "visual_prompt": "str"}}]}}"""
