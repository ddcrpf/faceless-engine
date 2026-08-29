"""Deterministic cost bounds for a production nobody has started yet.

Every price here is the price the ledger charges. The constants are defined in
this module and imported by the workers rather than duplicated, because an
estimate that disagrees with the charge is worse than no estimate: a creator
authorizes a maximum against these numbers.

Nothing in this module performs I/O. It reads a resolved configuration and a
brief and returns integer-cent bounds. No provider call, no tokenizer request,
no storage, no clock beyond the caller's.

An unpriced stage is not a free stage. When a price is missing the stage
contributes nothing to the totals and is reported by name, so the product can
refuse authorization instead of asking a creator to approve an unknown.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from engine.llm import MODEL_PRICES, WEB_SEARCH_CENTS, estimate_tokens, token_cents
from engine.profiles.config import EffectiveConfig

__all__ = [
    "DEFAULT_PRICING",
    "IMAGE_CENTS_PER_IMAGE",
    "MODEL_PRICES",
    "PRICING_VERSION",
    "PaidStage",
    "Pricing",
    "StageEstimate",
    "VOICE_CENTS_PER_CHAR",
    "WEB_SEARCH_CENTS",
    "estimate_stage_bounds",
]

# --------------------------------------------------------------------------
# Prices, shared with the workers that charge them
# --------------------------------------------------------------------------

#: ElevenLabs, cents per character. ~$0.30 per 1000 characters on the default
#: tier. Everything in this codebase counts in cents, so this is 30 cents per
#: 1000 characters -- see the note in `engine/workers/voicing.py` about the
#: dollars-per-char bug this shape prevents.
VOICE_CENTS_PER_CHAR = 30.0 / 1000

#: Flux 1.1 Pro on Replicate: ~$0.055 per image.
IMAGE_CENTS_PER_IMAGE = 5.5

#: The current renderer is local ffmpeg. Zero is a real price, not a missing
#: one, and it must not be reported as unpriced.
RENDER_CENTS = 0.0

#: The model the workers call. Estimation prices against the same entry the
#: ledger bills from.
ESTIMATE_MODEL = "claude-sonnet-4-6"

#: Bumped whenever any number above changes. It is a fingerprint input, so a
#: repricing makes every stored preview stale instead of silently authorizing
#: a production against yesterday's rates.
PRICING_VERSION = "2026-08-29.1"


# --------------------------------------------------------------------------
# Estimation assumptions
# --------------------------------------------------------------------------
#
# Stated rather than buried: the preview reports these to the creator, and a
# number whose assumption is invisible reads as a promise.

#: Words to characters, for a Hindi or Hinglish narration script. Voice is
#: billed per character, and Devanagari runs longer per word than Latin.
CHARS_PER_WORD = 6

#: How far a written script may land either side of its target word count.
WORD_TOLERANCE = 0.2

#: A revision is one more paid writing pass. The low and likely bounds assume
#: the first draft is kept; the high bound assumes one revision.
HIGH_SCRIPT_PASSES = 2

#: Prompt and response sizes for the planning calls, in characters, when the
#: configuration does not supply the prompt body.
_FALLBACK_PROMPT_CHARS = 2000


@dataclass(frozen=True)
class PaidStage:
    """A stage of production that can cost money."""

    key: str
    label: str


#: Ordered as production runs them. `topic` is absent on purpose: a production
#: started from a brief enters at TOPIC_APPROVED, so nobody pays a topic
#: proposal for it.
PAID_STAGES: tuple[PaidStage, ...] = (
    PaidStage("script", "Writing the script"),
    PaidStage("factcheck", "Checking the facts"),
    PaidStage("voice", "Recording the narration"),
    PaidStage("shot_plan", "Planning the shots"),
    PaidStage("image", "Creating the images"),
    PaidStage("render", "Rendering the video"),
)


@dataclass(frozen=True)
class Pricing:
    """The rates an estimate is built from.

    A `None` rate means the stage cannot be priced right now. That is a
    different fact from a rate of zero and the two must never collapse.
    """

    version: str
    model: str
    voice_cents_per_char: float | None
    image_cents_per_image: float | None
    render_cents: float | None
    web_search_cents: float | None
    llm_priced: bool = True

    def without(self, stage: str) -> Pricing:
        """The same rates with one stage's price removed."""
        if stage == "voice":
            return replace(self, voice_cents_per_char=None)
        if stage == "image":
            return replace(self, image_cents_per_image=None)
        if stage == "render":
            return replace(self, render_cents=None)
        if stage in ("script", "factcheck", "shot_plan"):
            return replace(self, llm_priced=False)
        raise ValueError(f"unknown stage {stage!r}")

    def prices(self, stage: str) -> bool:
        if stage == "voice":
            return self.voice_cents_per_char is not None
        if stage == "image":
            return self.image_cents_per_image is not None
        if stage == "render":
            return self.render_cents is not None
        if stage == "factcheck":
            return self.llm_priced and self.web_search_cents is not None
        return self.llm_priced


DEFAULT_PRICING = Pricing(
    version=PRICING_VERSION,
    model=ESTIMATE_MODEL,
    voice_cents_per_char=VOICE_CENTS_PER_CHAR,
    image_cents_per_image=IMAGE_CENTS_PER_IMAGE,
    render_cents=RENDER_CENTS,
    web_search_cents=WEB_SEARCH_CENTS,
)


@dataclass(frozen=True)
class StageEstimate:
    key: str
    label: str
    low_cents: int
    likely_cents: int
    high_cents: int
    units: int
    unit: str
    priced: bool
    assumptions: dict[str, Any]


# --------------------------------------------------------------------------
# Reading the configuration
# --------------------------------------------------------------------------


def _raw(config: EffectiveConfig | Mapping[str, Any]) -> Mapping[str, Any]:
    return config.raw if isinstance(config, EffectiveConfig) else config


def _number(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _target_words(raw: Mapping[str, Any]) -> int:
    prompts = raw.get("prompts") or {}
    return max(1, int(_number(prompts.get("target_words"), 130)))


def _target_duration_s(raw: Mapping[str, Any], brief: Mapping[str, Any]) -> float:
    production = raw.get("production") or {}
    supplied = brief.get("target_duration_s", production.get("target_duration_s"))
    return max(1.0, _number(supplied, 45))


def _shot_count(raw: Mapping[str, Any], duration_s: float) -> int:
    """The number of images this recipe will actually generate.

    Deliberately the same expression as `ken_burns.plan_shots`. Estimating with
    a different rounding rule would quietly disagree with the bill by an image.
    """
    visual = raw.get("visual") or {}
    shots_per_min = _number(visual.get("shots_per_minute"), 11)
    return max(1, round(duration_s / 60.0 * shots_per_min))


def _max_web_searches(raw: Mapping[str, Any]) -> int:
    tools = raw.get("factcheck_tools") or []
    total = 0
    for tool in tools:
        if isinstance(tool, Mapping):
            total += max(0, int(_number(tool.get("max_uses"), 0)))
    return total


def _prompt_chars(raw: Mapping[str, Any], key: str) -> int:
    prompts = raw.get("prompts") or {}
    body = prompts.get(key)
    return len(body) if isinstance(body, str) and body else _FALLBACK_PROMPT_CHARS


def _brief_chars(brief: Mapping[str, Any]) -> int:
    return sum(len(value) for value in brief.values() if isinstance(value, str))


# --------------------------------------------------------------------------
# Stage bounds
# --------------------------------------------------------------------------


def _cents(low: float, likely: float, high: float) -> tuple[int, int, int]:
    """Whole cents, rounded outward so the range never narrows on rounding."""
    return math.floor(low), round(likely), math.ceil(high)


def _unpriced(stage: PaidStage, units: int, unit: str, assumptions: dict) -> StageEstimate:
    return StageEstimate(
        key=stage.key, label=stage.label,
        low_cents=0, likely_cents=0, high_cents=0,
        units=units, unit=unit, priced=False, assumptions=assumptions,
    )


def _llm_stage(
    stage: PaidStage,
    *,
    pricing: Pricing,
    input_tokens: int,
    output_tokens: int,
    low_calls: int,
    likely_calls: int,
    high_calls: int,
    searches: tuple[int, int, int] = (0, 0, 0),
    extra: dict[str, Any] | None = None,
) -> StageEstimate:
    assumptions = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "calls": {"low": low_calls, "likely": likely_calls, "high": high_calls},
        "model": pricing.model,
        **(extra or {}),
    }
    if not pricing.prices(stage.key):
        return _unpriced(stage, high_calls, "calls", assumptions)

    per_call = token_cents(pricing.model, input_tokens, output_tokens)
    search_rate = pricing.web_search_cents or 0.0
    if any(searches):
        assumptions["web_searches"] = {
            "low": searches[0], "likely": searches[1], "high": searches[2]
        }
    low, likely, high = _cents(
        low_calls * per_call + searches[0] * search_rate,
        likely_calls * per_call + searches[1] * search_rate,
        high_calls * per_call + searches[2] * search_rate,
    )
    return StageEstimate(
        key=stage.key, label=stage.label,
        low_cents=low, likely_cents=likely, high_cents=high,
        units=high_calls, unit="calls", priced=True, assumptions=assumptions,
    )


def estimate_stage_bounds(
    config: EffectiveConfig | Mapping[str, Any],
    brief: Mapping[str, Any] | None = None,
    *,
    pricing: Pricing = DEFAULT_PRICING,
) -> list[StageEstimate]:
    """Integer-cent low, likely, and high bounds for each paid stage.

    Pure: the same configuration and brief always produce the same list.
    """
    raw = _raw(config)
    brief = dict(brief or {})

    words = _target_words(raw)
    duration_s = _target_duration_s(raw, brief)
    shots = _shot_count(raw, duration_s)
    low_words = math.floor(words * (1 - WORD_TOLERANCE))
    high_words = math.ceil(words * (1 + WORD_TOLERANCE))
    script_chars = words * CHARS_PER_WORD
    max_searches = _max_web_searches(raw)

    stages = {stage.key: stage for stage in PAID_STAGES}
    estimates: list[StageEstimate] = []

    # Writing: one paid pass, or two when the creator asks for a revision.
    script_in = estimate_tokens("x" * (_prompt_chars(raw, "script") + _brief_chars(brief)))
    estimates.append(
        _llm_stage(
            stages["script"], pricing=pricing,
            input_tokens=script_in,
            output_tokens=estimate_tokens("x" * (high_words * CHARS_PER_WORD)),
            low_calls=1, likely_calls=1, high_calls=HIGH_SCRIPT_PASSES,
            extra={"target_words": words, "revision_passes": HIGH_SCRIPT_PASSES - 1},
        )
    )

    # Fact-checking: one pass, whose cost is dominated by how much retrieval it
    # needs. The tool ceiling in the configuration is the high bound.
    factcheck_in = estimate_tokens("x" * (_prompt_chars(raw, "factcheck") + script_chars))
    estimates.append(
        _llm_stage(
            stages["factcheck"], pricing=pricing,
            input_tokens=factcheck_in,
            output_tokens=estimate_tokens("x" * script_chars),
            low_calls=1, likely_calls=1, high_calls=1,
            searches=(0, max_searches // 2, max_searches),
        )
    )

    # Narration: billed per character of the script that is actually written.
    voice_assumptions = {
        "characters": {
            "low": low_words * CHARS_PER_WORD,
            "likely": script_chars,
            "high": high_words * CHARS_PER_WORD,
        },
        "chars_per_word": CHARS_PER_WORD,
        "target_words": words,
    }
    if pricing.prices("voice"):
        rate = pricing.voice_cents_per_char
        low, likely, high = _cents(
            low_words * CHARS_PER_WORD * rate,
            script_chars * rate,
            high_words * CHARS_PER_WORD * rate,
        )
        estimates.append(
            StageEstimate(
                key="voice", label=stages["voice"].label,
                low_cents=low, likely_cents=likely, high_cents=high,
                units=script_chars, unit="characters", priced=True,
                assumptions=voice_assumptions,
            )
        )
    else:
        estimates.append(_unpriced(stages["voice"], script_chars, "characters", voice_assumptions))

    # Shot planning: one call over the finished script.
    shot_plan_in = estimate_tokens("x" * (_prompt_chars(raw, "shot_plan") + script_chars))
    estimates.append(
        _llm_stage(
            stages["shot_plan"], pricing=pricing,
            input_tokens=shot_plan_in,
            output_tokens=estimate_tokens("x" * (shots * 200)),
            low_calls=1, likely_calls=1, high_calls=1,
            extra={"shots": shots},
        )
    )

    # Images: one per shot, and the shot count is known exactly from the recipe,
    # so this stage has no spread. A retried pass reuses images already bought.
    image_assumptions = {
        "shots": shots,
        "target_duration_s": duration_s,
        "shots_per_minute": _number((raw.get("visual") or {}).get("shots_per_minute"), 11),
    }
    if pricing.prices("image"):
        total = shots * pricing.image_cents_per_image
        low, likely, high = _cents(total, total, total)
        estimates.append(
            StageEstimate(
                key="image", label=stages["image"].label,
                low_cents=low, likely_cents=likely, high_cents=high,
                units=shots, unit="images", priced=True, assumptions=image_assumptions,
            )
        )
    else:
        estimates.append(_unpriced(stages["image"], shots, "images", image_assumptions))

    # Rendering: local ffmpeg, so genuinely free rather than unknown.
    render_assumptions = {"renderer": (raw.get("render") or {}).get("renderer")}
    if pricing.prices("render"):
        low, likely, high = _cents(
            pricing.render_cents, pricing.render_cents, pricing.render_cents
        )
        estimates.append(
            StageEstimate(
                key="render", label=stages["render"].label,
                low_cents=low, likely_cents=likely, high_cents=high,
                units=1, unit="renders", priced=True, assumptions=render_assumptions,
            )
        )
    else:
        estimates.append(_unpriced(stages["render"], 1, "renders", render_assumptions))

    return estimates


def summarise_assumptions(
    config: EffectiveConfig | Mapping[str, Any],
    brief: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The choices that drove the numbers, in the creator's terms."""
    raw = _raw(config)
    brief = dict(brief or {})
    duration_s = _target_duration_s(raw, brief)
    production = raw.get("production") or {}
    return {
        "target_duration_s": duration_s,
        "target_words": _target_words(raw),
        "shots": _shot_count(raw, duration_s),
        "chars_per_word": CHARS_PER_WORD,
        "word_tolerance": WORD_TOLERANCE,
        "max_web_searches": _max_web_searches(raw),
        "revision_passes": HIGH_SCRIPT_PASSES - 1,
        "language_pack": brief.get("language_pack") or production.get("language_pack"),
        "recipe_key": brief.get("recipe_key") or production.get("recipe_key"),
        "renderer": (raw.get("render") or {}).get("renderer"),
        "pricing_version": PRICING_VERSION,
    }
