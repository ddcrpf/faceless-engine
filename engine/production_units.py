"""The units a production stage may spend, and the code that enforces them.

A stage may only be priced once something refuses to call its provider past a
ceiling. This module owns those ceilings and the checks that apply them, so the
estimator and the workers cannot describe different limits.

Every function here is pure. Nothing performs I/O, and nothing builds a string
sized by a configured number: an absurd configuration costs arithmetic, not
memory.

The ceilings are of two shapes:

- a *quantity* the code can count before the call -- script characters,
  narration seconds, shot count, image count, prompt bytes; and
- a *spend* ceiling for a call whose quantity nobody can count in advance.
  Server-side retrieval decides for itself how many iterations to run and how
  much text to bring back, so a fact-check pass is bounded by the money it may
  spend rather than by a token count.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

__all__ = [
    "CHARS_PER_WORD",
    "ENFORCED_UNITS",
    "FACTCHECK_MAX_INPUT_BYTES",
    "FACTCHECK_MAX_OUTPUT_TOKENS",
    "FACTCHECK_MAX_PASS_CENTS",
    "FACTCHECK_MAX_PROMPT_BYTES",
    "FACT_CHECK_PASSES",
    "MAX_SHOTS",
    "NARRATION_MAX_SECONDS",
    "NUMERIC_RANGES",
    "REVISION_PASSES",
    "SCRIPT_HARD_MAX_CHARACTERS",
    "SCRIPT_MAX_OUTPUT_TOKENS",
    "SCRIPT_MAX_PROMPT_BYTES",
    "SCRIPT_PASSES",
    "SHOT_PLAN_MAX_OUTPUT_TOKENS",
    "SHOT_PLAN_MAX_PROMPT_BYTES",
    "WORDS_PER_MINUTE_SLOW",
    "WORDS_PER_MINUTE_TYPICAL",
    "WORD_TOLERANCE",
    "ConfigOutOfRange",
    "UnitCeilingExceeded",
    "enforced_image_count",
    "enforced_script_characters",
    "enforced_shot_count",
    "enforce_narration_seconds",
    "enforce_byte_bound",
    "enforce_prompt_bytes",
    "enforce_script_length",
    "enforce_shot_count",
    "expected_narration_seconds",
    "expected_shot_count",
    "limits_digest",
    "narration_seconds",
    "search_ceiling",
    "shot_count",
    "shots_per_minute",
    "target_words",
    "voice_speed",
]


class ConfigOutOfRange(Exception):
    """A configured number is missing, malformed, or outside its accepted range."""


class UnitCeilingExceeded(Exception):
    """Work asked for more of a unit than this production is allowed to buy."""

    def __init__(self, unit: str, *, wanted: float, ceiling: float):
        self.unit = unit
        self.wanted = wanted
        self.ceiling = ceiling
        super().__init__(f"{unit}: {wanted} exceeds the enforced ceiling {ceiling}")


# --------------------------------------------------------------------------
# Accepted configuration ranges
# --------------------------------------------------------------------------

#: A value outside its range is reported, not clamped silently and not used: it
#: usually means a mistake, and an estimate built on it would describe a
#: production nobody intended.
NUMERIC_RANGES: dict[str, tuple[float, float]] = {
    "target_words": (1, 20_000),
    "shots_per_minute": (0.1, 600.0),
    "voice_speed": (0.05, 10.0),
    "search_max_uses": (0, 1_000),
}

#: Words to characters for a Hindi or Hinglish narration script. Voice is
#: billed per character, and Devanagari runs longer per word than Latin.
CHARS_PER_WORD = 6

#: How far a written script may land either side of its target word count
#: before the writing stage refuses it.
WORD_TOLERANCE = 0.25

#: Narration speed band, in words per minute, before the voice-speed multiplier.
WORDS_PER_MINUTE_SLOW = 90
WORDS_PER_MINUTE_TYPICAL = 130


# --------------------------------------------------------------------------
# Enforced ceilings
# --------------------------------------------------------------------------

#: No accepted script may be longer than this, whatever the configuration asks
#: for. Narration is billed per character, so this is the ceiling every later
#: media unit hangs from.
SCRIPT_HARD_MAX_CHARACTERS = 4_000

#: A rendered writing prompt larger than this is refused before it is sent.
#: Input tokens can never exceed input bytes for a byte-level tokenizer, so a
#: byte ceiling is a token ceiling.
SCRIPT_MAX_PROMPT_BYTES = 24_000
SCRIPT_MAX_OUTPUT_TOKENS = 2_000

FACTCHECK_MAX_PROMPT_BYTES = 24_000

#: Server-side retrieval appends its own result blocks to the next request, so
#: the input of a continuation is not something this code writes. The transport
#: measures each request before sending it and refuses one that is larger.
FACTCHECK_MAX_INPUT_BYTES = 48_000
FACTCHECK_MAX_OUTPUT_TOKENS = 16_000

#: The whole of one fact-check pass, including every continuation and every
#: server-side search it bills. The transport stops before the call that would
#: cross it, so this is a ceiling rather than an estimate.
FACTCHECK_MAX_PASS_CENTS = 175.0

SHOT_PLAN_MAX_PROMPT_BYTES = 24_000
SHOT_PLAN_MAX_OUTPUT_TOKENS = 4_000

#: The longest narration a production may take into shot planning. Voice speed
#: is configurable down to a twentieth of normal, so a script-character ceiling
#: alone does not bound the running time, and the running time is what buys
#: images.
NARRATION_MAX_SECONDS = 180.0

#: The most images one production may buy.
MAX_SHOTS = 40

#: SCRIPT_REVIEW -> SCRIPT_REVISING -> FACT_CHECKING: one revision pays for the
#: writing pass again and for a second complete fact-check. Further revisions
#: are separate creator decisions, and each one re-checks authorization before
#: any new paid work.
REVISION_PASSES = 1
SCRIPT_PASSES = 1 + REVISION_PASSES
FACT_CHECK_PASSES = 1 + REVISION_PASSES

#: Named so a stored preview goes stale the day one of them changes.
ENFORCED_UNITS: tuple[str, ...] = (
    "script_characters",
    "script_prompt_bytes",
    "script_output_tokens",
    "factcheck_pass_cents",
    "factcheck_input_bytes",
    "narration_characters",
    "narration_seconds",
    "shot_count",
    "image_count",
)


# --------------------------------------------------------------------------
# Reading the configuration
# --------------------------------------------------------------------------


def numeric(value: Any, name: str, default: float | None = None) -> float:
    """A configured number, or `ConfigOutOfRange` if it cannot be trusted."""
    low, high = NUMERIC_RANGES[name]
    if value is None:
        if default is None:
            raise ConfigOutOfRange(name)
        return default
    if isinstance(value, bool):
        raise ConfigOutOfRange(name)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigOutOfRange(name) from None
    if not math.isfinite(number) or number < low or number > high:
        raise ConfigOutOfRange(name)
    return number


def target_words(raw: Mapping[str, Any]) -> int:
    prompts = raw.get("prompts") or {}
    return int(numeric(prompts.get("target_words"), "target_words", default=130))


def voice_speed(raw: Mapping[str, Any]) -> float:
    settings = (raw.get("voice") or {}).get("settings") or {}
    return numeric(settings.get("speed"), "voice_speed", default=1.0)


def shots_per_minute(raw: Mapping[str, Any]) -> float:
    visual = raw.get("visual") or {}
    return numeric(visual.get("shots_per_minute"), "shots_per_minute", default=11.0)


def search_ceiling(raw: Mapping[str, Any]) -> int:
    """Total documented search budget across the fact-check tools."""
    total = 0
    for tool in raw.get("factcheck_tools") or []:
        if not isinstance(tool, Mapping):
            continue
        max_uses = tool.get("max_uses")
        if max_uses is None:
            raise ConfigOutOfRange("search_max_uses")
        total += int(numeric(max_uses, "search_max_uses"))
    return total


def shot_count(duration_s: float, per_minute: float) -> int:
    """Deliberately the same expression as `ken_burns.plan_shots`."""
    return max(1, round(duration_s / 60.0 * per_minute))


def narration_seconds(words: float, *, wpm: float, speed: float) -> float:
    return words / wpm * 60.0 / speed


# --------------------------------------------------------------------------
# The ceilings this configuration resolves to
# --------------------------------------------------------------------------


def enforced_script_characters(raw: Mapping[str, Any]) -> int:
    """The longest script this production will accept from the writer."""
    words = target_words(raw)
    return min(
        math.ceil(words * (1.0 + WORD_TOLERANCE) * CHARS_PER_WORD),
        SCRIPT_HARD_MAX_CHARACTERS,
    )


def enforced_shot_count(raw: Mapping[str, Any]) -> int:
    """The most shots this production will plan."""
    return min(
        shot_count(NARRATION_MAX_SECONDS, shots_per_minute(raw)),
        MAX_SHOTS,
    )


def enforced_image_count(raw: Mapping[str, Any]) -> int:
    """One image per shot, and never more shots than are allowed."""
    return enforced_shot_count(raw)


def expected_narration_seconds(raw: Mapping[str, Any]) -> float:
    words = target_words(raw)
    return narration_seconds(
        words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=voice_speed(raw)
    )


def expected_shot_count(raw: Mapping[str, Any]) -> int:
    return min(
        shot_count(expected_narration_seconds(raw), shots_per_minute(raw)),
        enforced_shot_count(raw),
    )


# --------------------------------------------------------------------------
# Enforcement
# --------------------------------------------------------------------------


def enforce_byte_bound(size: int, ceiling: int, *, unit: str) -> int:
    """Refuse a request body larger than its ceiling."""
    if size > ceiling:
        raise UnitCeilingExceeded(unit, wanted=size, ceiling=ceiling)
    return size


def enforce_prompt_bytes(prompt: str, ceiling: int, *, unit: str) -> int:
    """Refuse a prompt larger than its ceiling and return its measured size."""
    return enforce_byte_bound(len(prompt.encode("utf-8")), ceiling, unit=unit)


def enforce_script_length(body: str, ceiling: int) -> int:
    size = len(body)
    if size > ceiling:
        raise UnitCeilingExceeded("script_characters", wanted=size, ceiling=ceiling)
    return size


def enforce_narration_seconds(duration_s: float, ceiling: float = NARRATION_MAX_SECONDS) -> float:
    if duration_s > ceiling:
        raise UnitCeilingExceeded("narration_seconds", wanted=duration_s, ceiling=ceiling)
    return duration_s


def enforce_shot_count(count: int, ceiling: int) -> int:
    if count > ceiling:
        raise UnitCeilingExceeded("shot_count", wanted=count, ceiling=ceiling)
    return count


def limits_digest() -> dict[str, Any]:
    """Every enforced limit, for the preview fingerprint and the audit record."""
    return {
        "script_hard_max_characters": SCRIPT_HARD_MAX_CHARACTERS,
        "script_max_prompt_bytes": SCRIPT_MAX_PROMPT_BYTES,
        "script_max_output_tokens": SCRIPT_MAX_OUTPUT_TOKENS,
        "factcheck_max_prompt_bytes": FACTCHECK_MAX_PROMPT_BYTES,
        "factcheck_max_input_bytes": FACTCHECK_MAX_INPUT_BYTES,
        "factcheck_max_output_tokens": FACTCHECK_MAX_OUTPUT_TOKENS,
        "factcheck_max_pass_cents": FACTCHECK_MAX_PASS_CENTS,
        "shot_plan_max_prompt_bytes": SHOT_PLAN_MAX_PROMPT_BYTES,
        "shot_plan_max_output_tokens": SHOT_PLAN_MAX_OUTPUT_TOKENS,
        "narration_max_seconds": NARRATION_MAX_SECONDS,
        "max_shots": MAX_SHOTS,
        "script_passes": SCRIPT_PASSES,
        "fact_check_passes": FACT_CHECK_PASSES,
        "revision_passes": REVISION_PASSES,
        "chars_per_word": CHARS_PER_WORD,
        "word_tolerance": WORD_TOLERANCE,
        "words_per_minute_slow": WORDS_PER_MINUTE_SLOW,
        "words_per_minute_typical": WORDS_PER_MINUTE_TYPICAL,
        "numeric_ranges": {
            name: list(bounds) for name, bounds in sorted(NUMERIC_RANGES.items())
        },
        "enforced_units": list(ENFORCED_UNITS),
    }
