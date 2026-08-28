"""Safe, implemented choices for a production brief."""

from __future__ import annotations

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


def supported_options(
    cfg: EffectiveConfig | Mapping[str, Any], streams: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Return only choices backed by the current production path.

    Profiles contain worker-only provider and renderer settings. This boundary
    intentionally exposes just the inherited treatment, not those internals or
    a catalog that does not yet exist.
    """
    raw = cfg.raw if isinstance(cfg, EffectiveConfig) else cfg
    project_id = cfg.project_id if isinstance(cfg, EffectiveConfig) else None
    render = raw.get("render") if isinstance(raw.get("render"), Mapping) else {}
    music = render.get("music") if isinstance(render.get("music"), Mapping) else {}
    return {
        "language_packs": list(LANGUAGE_PACKS),
        "recipes": list(RECIPES),
        "streams": [
            {"key": str(stream["key"])}
            for stream in streams
            if project_id is not None
            and stream.get("enabled") is True
            and stream.get("key")
            and stream.get("project_id") == project_id
            and stream["key"] in schema.PRODUCIBLE_STREAM_KEYS
        ],
        "narrator": {
            "source": "inherited",
            "language_packs": _narrator_language_packs(raw),
        },
        "captions": {
            "source": "inherited",
            "script_presentations": _CAPTION_PRESENTATIONS,
        },
        "music": {"enabled": bool(music.get("enabled", False)), "can_toggle": True},
    }


def _narrator_language_packs(raw: Mapping[str, Any]) -> list[str]:
    voice = raw.get("voice")
    if not isinstance(voice, Mapping):
        return []
    if voice.get("model_id") in _MULTILINGUAL_VOICE_MODELS:
        return [item["key"] for item in LANGUAGE_PACKS]
    return []
