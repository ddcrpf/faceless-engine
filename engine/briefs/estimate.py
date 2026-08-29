"""Deterministic cost bounds for a production nobody has started yet.

Every price here is the price the ledger charges. The constants are defined in
this module and imported by the workers rather than duplicated, because an
estimate that disagrees with the charge is worse than no estimate: a creator
authorizes a maximum against these numbers.

The high bound is an authorization bound, not a comfortable guess. It is
derived from what the workers can actually spend -- per-state retry budgets,
server-tool continuation limits, the output-token ceilings the workers pass,
the fact-check that runs again after a revision, and the narration length that
decides how many images get bought. It is deliberately much wider than the
likely case, because the question it answers is "could this exceed what the
creator authorized", not "what will this probably cost".

An unpriced stage is not a free stage. When a rate is missing, or when no safe
ceiling can be computed at all, the stage contributes nothing to the totals and
is reported by name so the product can refuse authorization instead of asking a
creator to approve an unknown.

Nothing in this module performs I/O.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from engine.llm import MODEL_PRICES, WEB_SEARCH_CENTS, estimate_tokens, token_cents
from engine.pipeline import MAX_ATTEMPTS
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
    "summarise_assumptions",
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

#: The current renderer runs locally. Zero is a real price, not a missing one,
#: and it must not be reported as unpriced.
RENDER_CENTS = 0.0

#: The model the workers call.
ESTIMATE_MODEL = "claude-sonnet-4-6"

#: Bumped whenever any rate above changes. The whole pricing content is
#: fingerprinted, so this is a label rather than the identity.
PRICING_VERSION = "2026-08-29.2"


# --------------------------------------------------------------------------
# Worker limits the high bound is derived from
# --------------------------------------------------------------------------
#
# These mirror real code. If one of them moves, the authorization bound must
# move with it, so they are read from their source rather than copied.

#: `pipeline.fail` resets `attempts` on every transition, so each state carries
#: its own retry budget and every paid call in it can run this many times.
MAX_STAGE_ATTEMPTS = MAX_ATTEMPTS

#: `engine/workers/factcheck.py` passes this ceiling; the provider may bill up
#: to it regardless of how long the answer turns out to be.
FACTCHECK_MAX_OUTPUT_TOKENS = 16000

#: `LLM.complete` default, used by the script, revise, and shot-plan calls.
DEFAULT_MAX_OUTPUT_TOKENS = 4000

#: SCRIPT_REVIEW -> SCRIPT_REVISING -> FACT_CHECKING: a revision pays for the
#: writing pass again and for a second complete fact-check.
#:
#: The state machine does not bound how many times a person may request
#: changes. This covers one, which is the automatic path through first review;
#: further revisions are separate creator decisions that re-check budget before
#: any new paid work, so folding an unbounded loop in here would make every
#: preview unauthorizable rather than safe.
REVISION_PASSES = 1
FACT_CHECK_PASSES = 1 + REVISION_PASSES


# --------------------------------------------------------------------------
# Estimation assumptions
# --------------------------------------------------------------------------

#: Words to characters for a Hindi or Hinglish narration script. Voice is
#: billed per character, and Devanagari runs longer per word than Latin.
CHARS_PER_WORD = 6

#: How far a written script may land either side of its target word count.
WORD_TOLERANCE = 0.2

#: Narration speed band, in words per minute, before the configured voice speed
#: multiplier. The low end drives the high shot count: slower narration is a
#: longer video and a longer video buys more images.
WORDS_PER_MINUTE_SLOW = 90
WORDS_PER_MINUTE_TYPICAL = 130

#: Prompt sizes assumed when the configuration supplies no prompt body.
_FALLBACK_PROMPT_CHARS = 2000

#: Output characters assumed per planned shot.
_CHARS_PER_PLANNED_SHOT = 200


class UnboundedStage(Exception):
    """No safe ceiling exists for this stage, so it cannot be priced."""


@dataclass(frozen=True)
class PaidStage:
    key: str
    label: str


#: Ordered as production runs them. `topic` is absent on purpose: a production
#: started from a brief enters at TOPIC_APPROVED, so nobody pays for a topic
#: proposal.
PAID_STAGES: tuple[PaidStage, ...] = (
    PaidStage("script", "Writing the script"),
    PaidStage("factcheck", "Checking the facts"),
    PaidStage("voice", "Recording the narration"),
    PaidStage("shot_plan", "Planning the shots"),
    PaidStage("image", "Creating the images"),
    PaidStage("render", "Assembling the video"),
)
_STAGES = {stage.key: stage for stage in PAID_STAGES}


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

    def snapshot(self) -> dict[str, Any]:
        """Canonical pricing content, for the fingerprint and the audit record.

        Every rate, not just the version label: a priced and an unpriced
        preview of the same draft are different estimates and must not share a
        fingerprint.
        """
        return {
            "version": self.version,
            "model": self.model,
            "voice_cents_per_char": self.voice_cents_per_char,
            "image_cents_per_image": self.image_cents_per_image,
            "render_cents": self.render_cents,
            "web_search_cents": self.web_search_cents,
            "llm_priced": self.llm_priced,
            "model_prices": {
                name: dict(rates) for name, rates in sorted(MODEL_PRICES.items())
            },
        }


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
    """One production stage, in creator-facing terms.

    `assumptions` carries the cost drivers a creator can act on and the limits
    the high bound came from. It never carries a model, provider, or renderer
    identifier: those live in the pricing snapshot on the preview.
    """

    key: str
    label: str
    low_cents: int
    likely_cents: int
    high_cents: int
    units: int
    unit: str
    priced: bool
    assumptions: dict[str, Any] = field(default_factory=dict)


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


def _voice_speed(raw: Mapping[str, Any]) -> float:
    """The narration speed multiplier, or zero when it is unusable.

    Zero is returned rather than defaulted because a speed of zero or a
    negative one implies unbounded narration length, and the caller must treat
    that as unpriceable instead of quietly substituting 1.0.
    """
    settings = (raw.get("voice") or {}).get("settings") or {}
    speed = _number(settings.get("speed"), 1.0)
    return speed if speed > 0 else 0.0


def _shots_per_minute(raw: Mapping[str, Any]) -> float:
    return _number((raw.get("visual") or {}).get("shots_per_minute"), 11)


def _shot_count(duration_s: float, shots_per_minute: float) -> int:
    """The number of images the recipe will actually generate.

    Deliberately the same expression as `ken_burns.plan_shots`. Estimating with
    a different rounding rule would quietly disagree with the bill by an image.
    """
    return max(1, round(duration_s / 60.0 * shots_per_minute))


def _narration_seconds(words: int, *, wpm: float, speed: float) -> float:
    """How long the narration runs, which is what the renderer measures."""
    if speed <= 0 or wpm <= 0:
        raise UnboundedStage("narration length has no ceiling")
    return words / wpm * 60.0 / speed


def _search_ceiling(raw: Mapping[str, Any]) -> int:
    """Total documented search budget across the fact-check tools.

    A tool with no `max_uses` has no ceiling we can rely on, so the stage
    becomes unpriceable rather than being estimated at whatever we guess.
    """
    tools = raw.get("factcheck_tools") or []
    total = 0
    for tool in tools:
        if not isinstance(tool, Mapping):
            continue
        max_uses = tool.get("max_uses")
        if max_uses is None:
            raise UnboundedStage("a fact-check tool declares no usage ceiling")
        total += max(0, int(_number(max_uses, 0)))
    return total


def _prompt_chars(raw: Mapping[str, Any], key: str) -> int:
    prompts = raw.get("prompts") or {}
    body = prompts.get(key)
    return len(body) if isinstance(body, str) and body else _FALLBACK_PROMPT_CHARS


def _brief_chars(brief: Mapping[str, Any]) -> int:
    return sum(len(value) for value in brief.values() if isinstance(value, str))


# --------------------------------------------------------------------------
# Stage assembly
# --------------------------------------------------------------------------


def _cents(low: float, likely: float, high: float) -> tuple[int, int, int]:
    """Whole cents, rounded outward so the range never narrows on rounding."""
    return math.floor(low), round(likely), math.ceil(high)


def _unpriced(key: str, units: int, unit: str, assumptions: dict) -> StageEstimate:
    return StageEstimate(
        key=key, label=_STAGES[key].label,
        low_cents=0, likely_cents=0, high_cents=0,
        units=units, unit=unit, priced=False, assumptions=assumptions,
    )


def _priced(
    key: str, *, low: float, likely: float, high: float,
    units: int, unit: str, assumptions: dict,
) -> StageEstimate:
    low_c, likely_c, high_c = _cents(low, likely, high)
    return StageEstimate(
        key=key, label=_STAGES[key].label,
        low_cents=low_c, likely_cents=likely_c, high_cents=high_c,
        units=units, unit=unit, priced=True, assumptions=assumptions,
    )


def _llm_stage(
    key: str,
    *,
    pricing: Pricing,
    input_tokens: int,
    likely_output_tokens: int,
    max_output_tokens: int,
    likely_calls: int,
    max_calls: int,
    searches: tuple[int, int, int] = (0, 0, 0),
    extra: dict[str, Any] | None = None,
) -> StageEstimate:
    """One language-model stage.

    The high bound pays the provider's ceiling: `max_output_tokens` on every
    one of `max_calls` calls. That is what the worker permits, so it is what a
    creator's authorization has to cover.
    """
    assumptions = {
        "input_tokens": input_tokens,
        "likely_output_tokens": likely_output_tokens,
        "max_output_tokens": max_output_tokens,
        "likely_calls": likely_calls,
        "max_calls": max_calls,
        "max_attempts": MAX_STAGE_ATTEMPTS,
        **(extra or {}),
    }
    if any(searches):
        assumptions["web_searches"] = {
            "low": searches[0], "likely": searches[1], "high": searches[2]
        }
    if not pricing.prices(key):
        return _unpriced(key, max_calls, "calls", assumptions)

    likely_per_call = token_cents(pricing.model, input_tokens, likely_output_tokens)
    ceiling_per_call = token_cents(pricing.model, input_tokens, max_output_tokens)
    rate = pricing.web_search_cents or 0.0
    return _priced(
        key,
        low=likely_per_call + searches[0] * rate,
        likely=likely_calls * likely_per_call + searches[1] * rate,
        high=max_calls * ceiling_per_call + searches[2] * rate,
        units=max_calls, unit="calls", assumptions=assumptions,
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
    from engine.llm import AnthropicLLM

    raw = _raw(config)
    brief = dict(brief or {})

    words = _target_words(raw)
    low_words = max(1, math.floor(words * (1 - WORD_TOLERANCE)))
    high_words = math.ceil(words * (1 + WORD_TOLERANCE))
    script_chars = words * CHARS_PER_WORD
    speed = _voice_speed(raw)
    shots_per_minute = _shots_per_minute(raw)
    continuations = AnthropicLLM.MAX_CONTINUATIONS

    estimates: list[StageEstimate] = []

    # Writing. One pass normally; the ceiling is every retry of both the
    # original and the revision, each allowed its full output budget.
    script_in = estimate_tokens("x" * (_prompt_chars(raw, "script") + _brief_chars(brief)))
    estimates.append(
        _llm_stage(
            "script", pricing=pricing,
            input_tokens=script_in,
            likely_output_tokens=estimate_tokens("x" * (words * CHARS_PER_WORD)),
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            likely_calls=1,
            max_calls=(1 + REVISION_PASSES) * MAX_STAGE_ATTEMPTS,
            extra={"target_words": words, "revision_passes": REVISION_PASSES},
        )
    )

    # Fact-checking. Runs once after writing and again after a revision. Each
    # run may continue up to MAX_CONTINUATIONS times inside one call, and each
    # attempt of the state may repeat the whole thing.
    try:
        search_ceiling = _search_ceiling(raw)
        searches_bounded = True
    except UnboundedStage:
        search_ceiling = 0
        searches_bounded = False

    factcheck_in = estimate_tokens("x" * (_prompt_chars(raw, "factcheck") + script_chars))
    factcheck_max_calls = FACT_CHECK_PASSES * MAX_STAGE_ATTEMPTS * continuations
    factcheck_assumptions = {
        "fact_check_passes": FACT_CHECK_PASSES,
        "max_continuations": continuations,
        "search_ceiling_known": searches_bounded,
    }
    if not searches_bounded:
        estimates.append(
            _unpriced(
                "factcheck", factcheck_max_calls, "calls",
                {
                    "input_tokens": factcheck_in,
                    "max_output_tokens": FACTCHECK_MAX_OUTPUT_TOKENS,
                    "max_calls": factcheck_max_calls,
                    "max_attempts": MAX_STAGE_ATTEMPTS,
                    **factcheck_assumptions,
                },
            )
        )
    else:
        estimates.append(
            _llm_stage(
                "factcheck", pricing=pricing,
                input_tokens=factcheck_in,
                likely_output_tokens=estimate_tokens("x" * script_chars),
                max_output_tokens=FACTCHECK_MAX_OUTPUT_TOKENS,
                likely_calls=1,
                max_calls=factcheck_max_calls,
                # The tool budget applies per request, and every continuation
                # and every retry is a new request.
                searches=(
                    0,
                    search_ceiling // 2,
                    search_ceiling * continuations * FACT_CHECK_PASSES * MAX_STAGE_ATTEMPTS,
                ),
                extra=factcheck_assumptions,
            )
        )

    # Narration. Billed per character of whatever gets written, and a revision
    # means the whole script may be voiced twice.
    voice_units = {
        "characters": {
            "low": low_words * CHARS_PER_WORD,
            "likely": script_chars,
            "high": high_words * CHARS_PER_WORD * (1 + REVISION_PASSES),
        },
        "chars_per_word": CHARS_PER_WORD,
        "target_words": words,
        "revision_passes": REVISION_PASSES,
    }
    if pricing.prices("voice"):
        rate = pricing.voice_cents_per_char
        estimates.append(
            _priced(
                "voice",
                low=voice_units["characters"]["low"] * rate,
                likely=voice_units["characters"]["likely"] * rate,
                high=voice_units["characters"]["high"] * rate,
                units=script_chars, unit="characters", assumptions=voice_units,
            )
        )
    else:
        estimates.append(_unpriced("voice", script_chars, "characters", voice_units))

    # How long the narration runs decides how many images get bought. A speed
    # that cannot produce a finite duration makes the shot count unbounded.
    try:
        likely_shots = _shot_count(
            _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed),
            shots_per_minute,
        )
        high_shots = _shot_count(
            _narration_seconds(high_words, wpm=WORDS_PER_MINUTE_SLOW, speed=speed),
            shots_per_minute,
        )
        shots_bounded = True
    except UnboundedStage:
        likely_shots = high_shots = 0
        shots_bounded = False

    shot_assumptions = {
        "shots": {"likely": likely_shots, "high": high_shots},
        "shots_per_minute": shots_per_minute,
        "narration_speed": speed,
        "shot_count_known": shots_bounded,
    }

    # Shot planning: one call over the finished script, retried like any stage.
    shot_plan_in = estimate_tokens("x" * (_prompt_chars(raw, "shot_plan") + script_chars))
    estimates.append(
        _llm_stage(
            "shot_plan", pricing=pricing,
            input_tokens=shot_plan_in,
            likely_output_tokens=estimate_tokens("x" * (likely_shots * _CHARS_PER_PLANNED_SHOT)),
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            likely_calls=1,
            max_calls=MAX_STAGE_ATTEMPTS,
            extra={"planned_shots": likely_shots},
        )
    )

    # Images. A retry reuses what it already bought, but an image paid for and
    # lost before it was stored is bought again, once per failed attempt.
    image_assumptions = {
        **shot_assumptions,
        "lost_generation_allowance": MAX_STAGE_ATTEMPTS - 1,
    }
    if not shots_bounded or not pricing.prices("image"):
        estimates.append(_unpriced("image", likely_shots, "images", image_assumptions))
    else:
        rate = pricing.image_cents_per_image
        estimates.append(
            _priced(
                "image",
                low=likely_shots * rate,
                likely=likely_shots * rate,
                high=(high_shots + MAX_STAGE_ATTEMPTS - 1) * rate,
                units=likely_shots, unit="images", assumptions=image_assumptions,
            )
        )

    # Assembly runs locally, so it is genuinely free rather than unknown.
    render_assumptions = {"passes": MAX_STAGE_ATTEMPTS}
    if pricing.prices("render"):
        estimates.append(
            _priced(
                "render",
                low=pricing.render_cents, likely=pricing.render_cents,
                high=pricing.render_cents * MAX_STAGE_ATTEMPTS,
                units=1, unit="renders", assumptions=render_assumptions,
            )
        )
    else:
        estimates.append(_unpriced("render", 1, "renders", render_assumptions))

    return estimates


def summarise_assumptions(
    config: EffectiveConfig | Mapping[str, Any],
    brief: Mapping[str, Any] | None = None,
    *,
    pricing: Pricing = DEFAULT_PRICING,
) -> dict[str, Any]:
    """The choices that drove the numbers, in the creator's terms.

    No model, provider, or renderer identifier appears here: those belong to
    the pricing snapshot, which is an internal record.
    """
    raw = _raw(config)
    brief = dict(brief or {})
    words = _target_words(raw)
    speed = _voice_speed(raw)
    production = raw.get("production") or {}

    try:
        shots = {
            "likely": _shot_count(
                _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed),
                _shots_per_minute(raw),
            ),
            "high": _shot_count(
                _narration_seconds(
                    math.ceil(words * (1 + WORD_TOLERANCE)),
                    wpm=WORDS_PER_MINUTE_SLOW, speed=speed,
                ),
                _shots_per_minute(raw),
            ),
        }
        narration_s = round(
            _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed), 1
        )
    except UnboundedStage:
        shots = {"likely": None, "high": None}
        narration_s = None

    try:
        search_ceiling: int | None = _search_ceiling(raw)
    except UnboundedStage:
        search_ceiling = None

    return {
        "target_words": words,
        "estimated_narration_seconds": narration_s,
        "shots": shots,
        "chars_per_word": CHARS_PER_WORD,
        "word_tolerance": WORD_TOLERANCE,
        "narration_speed": speed,
        "search_ceiling": search_ceiling,
        "revision_passes": REVISION_PASSES,
        "retries_per_stage": MAX_STAGE_ATTEMPTS,
        "language_pack": brief.get("language_pack") or production.get("language_pack"),
        "recipe_key": brief.get("recipe_key") or production.get("recipe_key"),
        "pricing_version": pricing.version,
    }
