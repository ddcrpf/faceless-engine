"""Safe, implemented choices for a production brief."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from engine import schema
from engine.profiles.config import EffectiveConfig

LANGUAGE_PACKS = (
    {"key": "hindi", "label": "Hindi"},
    {"key": "hinglish", "label": "Hinglish"},
)

RECIPES = (
    {"key": "illustrated_documentary", "label": "Illustrated documentary"},
)

_MULTILINGUAL_VOICE_MODELS = frozenset({"eleven_multilingual_v2"})
_CAPTION_PRESENTATIONS = ["devanagari", "mixed", "roman"]


def supported_options(cfg: EffectiveConfig | Mapping[str, Any], streams: Any) -> dict[str, Any]:
    """Return only choices backed by the current production path.

    Profiles contain worker-only provider and renderer settings. This boundary
    intentionally exposes just the inherited treatment, not those internals or
    a catalog that does not yet exist.
    """
    raw = cfg.raw if isinstance(cfg, EffectiveConfig) else cfg
    raw = raw if isinstance(raw, Mapping) else {}
    project_id = cfg.project_id if isinstance(cfg, EffectiveConfig) else None
    render = raw.get("render") if isinstance(raw.get("render"), Mapping) else {}
    return {
        "language_packs": list(LANGUAGE_PACKS),
        "recipes": list(RECIPES),
        "streams": _supported_streams(project_id, streams),
        "narrator": {
            "source": "inherited",
            "language_packs": _narrator_language_packs(raw),
        },
        "captions": _caption_summary(render),
        "music": _music_summary(render),
    }


def _narrator_language_packs(raw: Mapping[str, Any]) -> list[str]:
    voice = raw.get("voice")
    if not isinstance(voice, Mapping):
        return []
    if voice.get("model_id") in _MULTILINGUAL_VOICE_MODELS:
        return [item["key"] for item in LANGUAGE_PACKS]
    return []


def _supported_streams(project_id: str | None, streams: Any) -> list[dict[str, str]]:
    if project_id is None or not isinstance(streams, Sequence) or isinstance(streams, (str, bytes)):
        return []
    return [
        {"key": stream["key"]}
        for stream in streams
        if isinstance(stream, Mapping)
        and stream.get("enabled") is True
        and isinstance(stream.get("key"), str)
        and stream.get("project_id") == project_id
        and stream["key"] in schema.PRODUCIBLE_STREAM_KEYS
    ]


def _caption_summary(render: Mapping[str, Any]) -> dict[str, Any]:
    captions = render.get("captions")
    if not isinstance(captions, Mapping) or not _valid_captions(captions):
        return {"available": False}
    return {
        "source": "inherited",
        "script_presentations": _CAPTION_PRESENTATIONS,
    }


def _music_summary(render: Mapping[str, Any]) -> dict[str, Any]:
    music = render.get("music")
    if not isinstance(music, Mapping) or not _valid_music(music):
        return {"available": False}
    return {"enabled": music["enabled"], "can_toggle": True}


def _valid_captions(captions: Mapping[str, Any]) -> bool:
    size = captions.get("size_px")
    safe_area = captions.get("safe_area_bottom_pct")
    return (
        isinstance(size, int)
        and not isinstance(size, bool)
        and size > 0
        and isinstance(safe_area, (int, float))
        and not isinstance(safe_area, bool)
        and math.isfinite(safe_area)
        and 0 <= safe_area < 100
    )


def _valid_music(music: Mapping[str, Any]) -> bool:
    gain = music.get("gain_db")
    return (
        isinstance(music.get("enabled"), bool)
        and isinstance(gain, (int, float))
        and not isinstance(gain, bool)
        and math.isfinite(gain)
    )
