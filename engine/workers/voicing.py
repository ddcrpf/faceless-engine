"""Voicing worker — ElevenLabs TTS.

Reads the approved script, calls ElevenLabs with-timestamps endpoint,
uploads the MP3 to storage, writes an asset row with word-level timestamps
baked into params, then moves the video to VOICE_REVIEW so the operator
can hear the audio before image generation spend is committed.

DESIGN.md: store voice_id AND model_id on the asset row; use provider
timestamps for caption alignment, not Whisper ASR.
"""

from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path

import requests
from sqlalchemy import desc, select

from engine import cost, profiles, schema, spend, storage
from engine import production_authorization as authz
from engine import production_units as units
from engine.briefs import estimate
from engine.briefs.estimate import VOICE_CENTS_PER_CHAR
from engine.db import tx
from engine.pipeline import WorkClaim, transition, worker
from engine.states import State

_EL_BASE = "https://api.elevenlabs.io/v1"
# The rate lives in engine/briefs/estimate.py so the cost preview a creator
# authorizes against and the charge recorded here can never drift apart. The
# amount is unchanged; only its home moved.
#
# Everything in this codebase counts in CENTS. $0.30/1000 chars is 30 cents per
# 1000 chars, i.e. 0.03 cents/char. An earlier constant was `0.30 / 1000` =
# 0.0003, which is dollars-per-char written into a cents field -- understating
# voice cost 100x. A 700-char script recorded 0.21 cents against a real 21 cents.
_COST_PER_CHAR = VOICE_CENTS_PER_CHAR


def _api_key() -> str:
    spend.assert_live("elevenlabs")
    return os.environ["ELEVENLABS_API_KEY"]


def _chars_to_words(
    chars: list[str],
    starts: list[float],
    ends: list[float],
) -> list[dict]:
    """Convert character-level alignment to word-level timestamps."""
    words: list[dict] = []
    cur_word: list[str] = []
    w_start = 0.0

    for ch, st, en in zip(chars, starts, ends, strict=False):
        if ch in (" ", "\n", "\t"):
            if cur_word:
                words.append({"word": "".join(cur_word), "start_s": w_start, "end_s": en})
                cur_word = []
        else:
            if not cur_word:
                w_start = st
            cur_word.append(ch)

    if cur_word:
        words.append({"word": "".join(cur_word), "start_s": w_start, "end_s": ends[-1]})

    return words


@worker(State.VOICING)
def voice(claim: WorkClaim) -> None:
    video_id = claim.video_id
    v, sv = schema.videos, schema.script_versions
    with tx() as conn:
        row = conn.execute(select(v.c.channel_id).where(v.c.id == video_id)).one()
        script_row = conn.execute(
            select(sv.c.body).where(sv.c.video_id == video_id)
            .order_by(desc(sv.c.n)).limit(1)
        ).one()

    cfg = profiles.resolve(video_id)
    voice_cfg = cfg["voice"]
    voice_id = voice_cfg["voice_id"]
    model_id = voice_cfg["model_id"]
    settings = voice_cfg.get("settings", {})

    # Narration is billed per character, so the script's length is the whole of
    # this stage's spend. Checked here rather than at the gate: a revoice
    # re-enters this worker, and the script may have changed since.
    with authz.enforcing(video_id, stage="voice"):
        characters = units.enforce_script_length(
            script_row.body, units.enforced_script_characters(cfg.raw)
        )
    authz.authorize(
        video_id,
        stage="voice",
        high_incremental_cents=estimate.voice_cents(characters),
    )

    resp = requests.post(
        f"{_EL_BASE}/text-to-speech/{voice_id}/with-timestamps",
        headers={"xi-api-key": _api_key(), "Content-Type": "application/json"},
        json={
            "text": script_row.body,
            "model_id": model_id,
            "voice_settings": {
                "stability": float(settings.get("stability", 0.5)),
                "similarity_boost": float(settings.get("similarity_boost", 0.75)),
                "speed": float(settings.get("speed", 1.0)),
            },
            "output_format": "mp3_44100_128",
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()

    audio_bytes = base64.b64decode(data["audio_base64"])
    alignment = data.get("alignment", {})
    chars = alignment.get("characters", [])
    char_starts = alignment.get("character_start_times_seconds", [])
    char_ends = alignment.get("character_end_times_seconds", [])

    word_timestamps = _chars_to_words(chars, char_starts, char_ends)
    duration_s = char_ends[-1] if char_ends else 0.0

    key = f"videos/{video_id}/voice.mp3"
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        f.write(audio_bytes)
        tmp = Path(f.name)

    try:
        uri = storage.upload(tmp, key)
    finally:
        tmp.unlink(missing_ok=True)

    cost_cents = len(script_row.body) * _COST_PER_CHAR

    with tx() as conn:
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id,
                kind="voice",
                uri=uri,
                provider="elevenlabs",
                model_id=model_id,
                provider_ref=voice_id,
                duration_s=duration_s,
                bytes=len(audio_bytes),
                cost_cents=cost_cents,
                params={"word_timestamps": word_timestamps},
            )
        )
        cost.record(
            conn, channel_id=row.channel_id, video_id=video_id,
            kind="voice", provider="elevenlabs", cents=cost_cents, detail=model_id,
            model=model_id,
        )
        transition(conn, claim, State.VOICE_REVIEW)
