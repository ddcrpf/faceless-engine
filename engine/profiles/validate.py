"""Validation of a resolved configuration.

Ported from engine/niche.py. Two differences from the original:

  - It runs on the *resolved* config, not on a file. An invalid state is
    reachable by combining two individually valid layers, so validating each
    layer at edit time is not sufficient.
  - The form count counts enabled forms, because a layer may disable one.
"""

from __future__ import annotations

import math
from typing import Any

from engine.profiles.config import ProfileError


class MediaProfileError(ProfileError):
    """An invalid effective caption or music treatment."""

REQUIRED_KEYS = {
    "forms",
    "prompts",
    "voice",
    "visual",
    "render",
    "review",
    "publish",
    "factcheck_tools",
}

# Not arbitrary: fewer than 3 structures and consecutive videos start reading as
# templated, which is the YPP inauthentic-content trigger.
MIN_ENABLED_FORMS = 3

REQUIRED_PROMPTS = ("topic", "script", "factcheck")
_PRODUCTION_LANGUAGES = frozenset({"hindi", "hinglish"})
_PRODUCTION_PRESENTATIONS = {
    "hindi": frozenset({"devanagari", "mixed"}),
    "hinglish": frozenset({"roman", "mixed"}),
}
_PRODUCTION_RECIPES = frozenset({"illustrated_documentary"})


def validate_effective(cfg: dict[str, Any]) -> None:
    validate_non_media_effective(cfg)
    _validate_render(cfg.get("render"))


def validate_non_media_effective(cfg: dict[str, Any]) -> None:
    missing = REQUIRED_KEYS - set(cfg)
    if missing:
        raise ProfileError(f"resolved config missing keys: {sorted(missing)}")

    _validate_forms(cfg["forms"])

    for kind in REQUIRED_PROMPTS:
        if kind not in cfg["prompts"]:
            raise ProfileError(f"missing prompt: {kind}")

    _validate_factcheck_tools(cfg.get("factcheck_tools"))
    _validate_voice(cfg.get("voice", {}))
    if "production" in cfg:
        _validate_production(cfg["production"])


def _validate_forms(forms: Any) -> None:
    if not forms:
        raise ProfileError("resolved config must define at least one form")
    # A dict here bypasses the keyed-list merge entirely, so it has to fail as a
    # config error rather than as a TypeError from the comprehension below.
    if not isinstance(forms, list) or not all(isinstance(f, dict) and "key" in f for f in forms):
        raise ProfileError("forms must be a list of entries, each with a 'key'")
    keys = [f["key"] for f in forms]
    if len(keys) != len(set(keys)):
        raise ProfileError("duplicate form keys")
    enabled = [f for f in forms if f.get("enabled", True)]
    if len(enabled) < MIN_ENABLED_FORMS:
        raise ProfileError(
            f"resolved config must define >= 3 forms (anti-template requirement); "
            f"{len(enabled)} enabled"
        )


def _validate_factcheck_tools(tools: Any) -> None:
    # A fact-checker with no tools has no retrieval: it grades claims from memory
    # and fabricates the `sources` it returns, which is worse than no check at
    # all because the output looks authoritative.
    if not tools:
        raise ProfileError(
            "missing factcheck_tools: the fact-checker needs retrieval, or it "
            "grades claims from memory and invents its sources"
        )
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        raise ProfileError("factcheck_tools must be a list of tool definitions")
    for t in tools:
        if "type" not in t or "name" not in t:
            raise ProfileError(f"factcheck_tools entry needs 'type' and 'name': {t!r}")


def _validate_voice(voice: dict[str, Any]) -> None:
    # Placeholders pass a presence check but fail at call time. voice_id shipped
    # as REPLACE_ME in both niches, so voicing 404'd on every attempt while
    # validation reported the config fine.
    for field in ("voice_id", "model_id"):
        value = voice.get(field)
        if not value:
            raise ProfileError(f"missing voice.{field}")
        if str(value).strip().upper().startswith("REPLACE_ME"):
            raise ProfileError(
                f"voice.{field} is still the placeholder {value!r} -- set a real value"
            )


def _validate_production(production: Any) -> None:
    """Validate the six creator-editable production defaults as one recipe."""
    if not isinstance(production, dict):
        raise ProfileError("production settings must be an object")
    required = {
        "language_pack",
        "register",
        "script_presentation",
        "recipe_key",
        "target_duration_s",
        "hook_enabled",
    }
    if required - set(production):
        raise ProfileError("production settings must define the complete recipe")
    language = production["language_pack"]
    if language not in _PRODUCTION_LANGUAGES:
        raise ProfileError("production language must be Hindi or Hinglish")
    if not isinstance(production["register"], str) or not production["register"].strip():
        raise ProfileError("production register is required")
    if production["script_presentation"] not in _PRODUCTION_PRESENTATIONS[language]:
        raise ProfileError("production script presentation is incompatible with language")
    if production["recipe_key"] not in _PRODUCTION_RECIPES:
        raise ProfileError("production recipe is not available")
    duration = production["target_duration_s"]
    if not isinstance(duration, int) or isinstance(duration, bool) or duration <= 0:
        raise ProfileError("production target duration must be a positive whole number")
    if not isinstance(production["hook_enabled"], bool):
        raise ProfileError("production hook setting must be true or false")


def _validate_render(render: Any) -> None:
    if not isinstance(render, dict):
        raise MediaProfileError("render settings must be an object")
    captions = render.get("captions")
    if not isinstance(captions, dict):
        raise MediaProfileError("render captions settings must be an object")
    size = captions.get("size_px")
    safe_area = captions.get("safe_area_bottom_pct")
    if (
        not isinstance(size, int)
        or isinstance(size, bool)
        or size <= 0
        or not _finite_number(safe_area)
        or not 0 <= safe_area < 100
    ):
        raise MediaProfileError("render captions settings are invalid")
    music = render.get("music")
    if not isinstance(music, dict):
        raise MediaProfileError("render music settings must be an object")
    if not isinstance(music.get("enabled"), bool) or not _finite_number(music.get("gain_db")):
        raise MediaProfileError("render music settings are invalid")


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
