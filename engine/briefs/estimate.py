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

from engine.llm import (
    MODEL_CONTEXT_TOKENS,
    MODEL_PRICES,
    WEB_SEARCH_CENTS,
    UnknownModelPrice,
    estimate_tokens,
    token_cents,
)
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
    "ESTIMATOR_VERSION",
    "estimate_stage_bounds",
    "limits_digest",
    "summarise_assumptions",
]

#: Bumped whenever the shape of the estimate changes, independently of the
#: rates. A different formula over identical prices is a different estimate, so
#: it has to be able to stale a stored preview.
ESTIMATOR_VERSION = "2026-08-29.3"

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
PRICING_VERSION = "2026-08-29.3"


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

#: Characters per token for the scripts this product writes. Devanagari
#: tokenizes far denser than Latin -- often one or two characters per token
#: against roughly four for English -- so the Latin default would understate
#: every Hindi and Hinglish estimate several times over. Used for the likely
#: case only; the high bound prices input at the context window instead.
SCRIPT_CHARS_PER_TOKEN = 2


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
            "model_context_tokens": dict(sorted(MODEL_CONTEXT_TOKENS.items())),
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
    """One production stage.

    `drivers` is creator-facing: the choices and quantities a person can act
    on. `limits` is internal: the worker ceilings and provider mechanics the
    high bound was derived from. The two are kept apart because the second set
    is evidence for an audit, not language for a product surface.
    """

    key: str
    label: str
    low_cents: int
    likely_cents: int
    high_cents: int
    units: int
    unit: str
    priced: bool
    unpriced_reason: str | None = None
    drivers: dict[str, Any] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=dict)


def limits_digest() -> dict[str, Any]:
    """Every worker limit and catalog input the high bound depends on.

    Fingerprinted, so raising a retry budget or an output ceiling stales a
    stored preview instead of silently widening what a start may spend.
    """
    return {
        "max_stage_attempts": MAX_STAGE_ATTEMPTS,
        "max_continuations": _max_continuations(),
        "factcheck_max_output_tokens": FACTCHECK_MAX_OUTPUT_TOKENS,
        "default_max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
        "fact_check_passes": FACT_CHECK_PASSES,
        "revision_passes": REVISION_PASSES,
        "chars_per_word": CHARS_PER_WORD,
        "word_tolerance": WORD_TOLERANCE,
        "words_per_minute_slow": WORDS_PER_MINUTE_SLOW,
        "words_per_minute_typical": WORDS_PER_MINUTE_TYPICAL,
        "script_chars_per_token": SCRIPT_CHARS_PER_TOKEN,
    }


def _max_continuations() -> int:
    from engine.llm import AnthropicLLM

    return AnthropicLLM.MAX_CONTINUATIONS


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
    settings = (raw.get("voice") or {}).get("settings") or {}
    speed = _number(settings.get("speed"), 1.0)
    return speed if speed > 0 else 0.0


def _shots_per_minute(raw: Mapping[str, Any]) -> float:
    return _number((raw.get("visual") or {}).get("shots_per_minute"), 11)


def _shot_count(duration_s: float, shots_per_minute: float) -> int:
    """Deliberately the same expression as `ken_burns.plan_shots`."""
    return max(1, round(duration_s / 60.0 * shots_per_minute))


def _narration_seconds(words: int, *, wpm: float, speed: float) -> float:
    if speed <= 0 or wpm <= 0:
        raise UnboundedStage("narration length has no ceiling")
    return words / wpm * 60.0 / speed


def _search_ceiling(raw: Mapping[str, Any]) -> int:
    """Total documented search budget across the fact-check tools."""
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
# Why a stage cannot be priced, in creator language
# --------------------------------------------------------------------------

UNBOUNDED_SCRIPT_REASON = (
    "The finished script has no length limit yet, so the most this could cost "
    "cannot be worked out in advance."
)
UNBOUNDED_NARRATION_REASON = (
    "The number of images depends on how long the narration runs, and that has "
    "no length limit yet."
)
NO_RATE_REASON = "There is no current price for this step."
UNBOUNDED_SEARCH_REASON = (
    "Fact-checking has no limit on how much research it may do."
)


def _cents(low: float, likely: float, high: float) -> tuple[int, int, int]:
    """Whole cents, rounded outward so the range never narrows on rounding."""
    return math.floor(low), round(likely), math.ceil(high)


def _unpriced(
    key: str, *, reason: str, units: int, unit: str,
    drivers: dict | None = None, limits: dict | None = None,
) -> StageEstimate:
    return StageEstimate(
        key=key, label=_STAGES[key].label,
        low_cents=0, likely_cents=0, high_cents=0,
        units=units, unit=unit, priced=False, unpriced_reason=reason,
        drivers=drivers or {}, limits=limits or {},
    )


def _priced(
    key: str, *, low: float, likely: float, high: float, units: int, unit: str,
    drivers: dict | None = None, limits: dict | None = None,
) -> StageEstimate:
    low_c, likely_c, high_c = _cents(low, likely, high)
    return StageEstimate(
        key=key, label=_STAGES[key].label,
        low_cents=low_c, likely_cents=likely_c, high_cents=high_c,
        units=units, unit=unit, priced=True, drivers=drivers or {},
        limits=limits or {},
    )


def _language_stage(
    key: str,
    *,
    pricing: Pricing,
    likely_input_tokens: int,
    likely_output_tokens: int,
    max_output_tokens: int,
    likely_calls: int,
    max_calls: int,
    searches: tuple[int, int, int] = (0, 0, 0),
    search_bounded: bool = True,
    drivers: dict[str, Any] | None = None,
) -> StageEstimate:
    """A stage that calls the language model.

    The high bound prices every permitted call at the provider's own ceilings:
    a full context window in, `max_output_tokens` out. That is the only pair of
    numbers the provider actually enforces. Estimating the rendered prompt
    instead would understate it, because the prompt carries few-shot examples
    that are prior human-edited scripts of no fixed length, and because
    characters-per-token is not a safe conversion for Devanagari.

    Each continuation resends the previous assistant turn and its search
    results, so input grows per call. Pricing every call at the context ceiling
    is the conservative recurrence for that growth.
    """
    context = MODEL_CONTEXT_TOKENS.get(pricing.model)
    limits = {
        "input_tokens_ceiling": context,
        "max_output_tokens": max_output_tokens,
        "likely_calls": likely_calls,
        "max_calls": max_calls,
        "max_stage_attempts": MAX_STAGE_ATTEMPTS,
        "searches": {"low": searches[0], "likely": searches[1], "high": searches[2]},
    }
    drivers = drivers or {}

    if not pricing.prices(key):
        return _unpriced(key, reason=NO_RATE_REASON, units=max_calls, unit="calls",
                         drivers=drivers, limits=limits)
    if not search_bounded:
        return _unpriced(key, reason=UNBOUNDED_SEARCH_REASON, units=max_calls,
                         unit="calls", drivers=drivers, limits=limits)
    if context is None:
        # No published input ceiling for this model, so the input side of the
        # bill has no ceiling either.
        return _unpriced(key, reason=NO_RATE_REASON, units=max_calls, unit="calls",
                         drivers=drivers, limits=limits)
    try:
        likely_per_call = token_cents(
            pricing.model, likely_input_tokens, likely_output_tokens
        )
        ceiling_per_call = token_cents(pricing.model, context, max_output_tokens)
    except UnknownModelPrice:
        # A model nobody has priced cannot bound anything. Refusing to price is
        # the answer; raising out of a preview is not.
        return _unpriced(key, reason=NO_RATE_REASON, units=max_calls, unit="calls",
                         drivers=drivers, limits=limits)

    rate = pricing.web_search_cents or 0.0
    return _priced(
        key,
        low=likely_per_call + searches[0] * rate,
        likely=likely_calls * likely_per_call + searches[1] * rate,
        high=max_calls * ceiling_per_call + searches[2] * rate,
        units=max_calls, unit="calls", drivers=drivers, limits=limits,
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
    script_chars = words * CHARS_PER_WORD
    speed = _voice_speed(raw)
    continuations = _max_continuations()

    try:
        search_ceiling = _search_ceiling(raw)
        search_bounded = True
    except UnboundedStage:
        search_ceiling = 0
        search_bounded = False

    estimates: list[StageEstimate] = []

    # Writing. One pass normally; the ceiling is every retry of the original
    # and of the revision.
    estimates.append(
        _language_stage(
            "script", pricing=pricing,
            likely_input_tokens=estimate_tokens(
                "x" * (_prompt_chars(raw, "script") + _brief_chars(brief)),
                chars_per_token=SCRIPT_CHARS_PER_TOKEN,
            ),
            likely_output_tokens=estimate_tokens(
                "x" * script_chars, chars_per_token=SCRIPT_CHARS_PER_TOKEN
            ),
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            likely_calls=1,
            max_calls=(1 + REVISION_PASSES) * MAX_STAGE_ATTEMPTS,
            drivers={"target_words": words, "revisions_covered": REVISION_PASSES},
        )
    )

    # Fact-checking runs after writing and again after a revision, and each run
    # may continue up to the provider's pause limit inside a single call.
    estimates.append(
        _language_stage(
            "factcheck", pricing=pricing,
            likely_input_tokens=estimate_tokens(
                "x" * (_prompt_chars(raw, "factcheck") + script_chars),
                chars_per_token=SCRIPT_CHARS_PER_TOKEN,
            ),
            likely_output_tokens=estimate_tokens(
                "x" * script_chars, chars_per_token=SCRIPT_CHARS_PER_TOKEN
            ),
            max_output_tokens=FACTCHECK_MAX_OUTPUT_TOKENS,
            likely_calls=1,
            max_calls=FACT_CHECK_PASSES * MAX_STAGE_ATTEMPTS * continuations,
            searches=(
                0,
                search_ceiling // 2,
                search_ceiling * continuations * FACT_CHECK_PASSES * MAX_STAGE_ATTEMPTS,
            ),
            search_bounded=search_bounded,
            drivers={"research_allowance": search_ceiling if search_bounded else None},
        )
    )

    # Narration is billed per character of the script that actually gets
    # written, and nothing bounds that: a reviewer may replace the script with
    # any text at all through the Gate 2 edit, into an unbounded column.
    voice_drivers = {"target_words": words, "narration_speed": speed}
    estimates.append(
        _unpriced(
            "voice",
            reason=NO_RATE_REASON if not pricing.prices("voice") else UNBOUNDED_SCRIPT_REASON,
            units=script_chars, unit="characters", drivers=voice_drivers,
            limits={"script_length_bounded": False},
        )
    )

    try:
        likely_shots = _shot_count(
            _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed),
            _shots_per_minute(raw),
        )
        narration_s = round(
            _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed), 1
        )
    except UnboundedStage:
        likely_shots = 0
        narration_s = None

    # Shot planning bills like any other language call.
    estimates.append(
        _language_stage(
            "shot_plan", pricing=pricing,
            likely_input_tokens=estimate_tokens(
                "x" * (_prompt_chars(raw, "shot_plan") + script_chars),
                chars_per_token=SCRIPT_CHARS_PER_TOKEN,
            ),
            likely_output_tokens=estimate_tokens(
                "x" * (likely_shots * _CHARS_PER_PLANNED_SHOT),
                chars_per_token=SCRIPT_CHARS_PER_TOKEN,
            ),
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            likely_calls=1,
            max_calls=MAX_STAGE_ATTEMPTS,
            drivers={"planned_shots": likely_shots},
        )
    )

    # Images follow the same unbounded narration, so their count is unbounded.
    estimates.append(
        _unpriced(
            "image",
            reason=NO_RATE_REASON if not pricing.prices("image") else UNBOUNDED_NARRATION_REASON,
            units=likely_shots, unit="images",
            drivers={"planned_shots": likely_shots, "estimated_seconds": narration_s},
            limits={"narration_length_bounded": False},
        )
    )

    # Assembly runs locally, so it is genuinely free rather than unknown.
    if pricing.prices("render"):
        estimates.append(
            _priced(
                "render",
                low=pricing.render_cents, likely=pricing.render_cents,
                high=pricing.render_cents * MAX_STAGE_ATTEMPTS,
                units=1, unit="renders",
                limits={"max_stage_attempts": MAX_STAGE_ATTEMPTS},
            )
        )
    else:
        estimates.append(
            _unpriced("render", reason=NO_RATE_REASON, units=1, unit="renders")
        )

    return estimates


def summarise_assumptions(
    config: EffectiveConfig | Mapping[str, Any],
    brief: Mapping[str, Any] | None = None,
    *,
    pricing: Pricing = DEFAULT_PRICING,
) -> dict[str, Any]:
    """The choices that drove the numbers, in the creator's terms.

    No model, provider, renderer, token ceiling, or retry mechanic appears
    here. Those are internal evidence, kept on the persisted record.
    """
    raw = _raw(config)
    brief = dict(brief or {})
    words = _target_words(raw)
    speed = _voice_speed(raw)
    production = raw.get("production") or {}

    try:
        narration_s = round(
            _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed), 1
        )
        shots = _shot_count(narration_s, _shots_per_minute(raw))
    except UnboundedStage:
        narration_s = None
        shots = None

    try:
        research_allowance: int | None = _search_ceiling(raw)
    except UnboundedStage:
        research_allowance = None

    return {
        "target_words": words,
        "estimated_narration_seconds": narration_s,
        "planned_shots": shots,
        "narration_speed": speed,
        "research_allowance": research_allowance,
        "revisions_covered": REVISION_PASSES,
        "language_pack": brief.get("language_pack") or production.get("language_pack"),
        "recipe_key": brief.get("recipe_key") or production.get("recipe_key"),
        "pricing_version": pricing.version,
    }
