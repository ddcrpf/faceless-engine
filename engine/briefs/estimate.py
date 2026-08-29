"""Deterministic cost bounds for a production nobody has started yet.

Every price here is the price the ledger charges. The constants are defined in
this module and imported by the workers rather than duplicated, because an
estimate that disagrees with the charge is worse than no estimate: a creator
authorizes a maximum against these numbers.

A stage is priced only when something actually enforces a ceiling on what it
can spend. Those ceilings live in `engine/production_units.py` and are applied
by the workers before the provider is called, so every `high_cents` below is
the arithmetic consequence of a limit that real code refuses to cross -- not an
approximation of a provider's bill.

What the high bound does *not* carry is a retry tree. `engine.production_
authorization` is asked again immediately before every paid call, including
every retry, revision, revoice, and revisualization, and refuses the call that
would cross the captured maximum. Total spend is therefore bounded by the
authorization rather than by multiplying this estimate by an attempt count, and
this estimate describes what one clean production costs.

An unpriced stage is not a free stage. It contributes nothing to the totals and
is reported by name and reason.

Nothing in this module performs I/O.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from engine.llm import (
    MODEL_PRICES,
    WEB_SEARCH_CENTS,
    call_ceiling_cents,
    token_cents,
)
from engine.pipeline import MAX_ATTEMPTS
from engine.production_units import (
    CHARS_PER_WORD,
    ENFORCED_UNITS,
    FACT_CHECK_PASSES,
    FACTCHECK_MAX_OUTPUT_TOKENS,
    FACTCHECK_MAX_PASS_CENTS,
    FACTCHECK_MAX_PROMPT_BYTES,
    REVISION_PASSES,
    SCRIPT_MAX_OUTPUT_TOKENS,
    SCRIPT_MAX_PROMPT_BYTES,
    SCRIPT_PASSES,
    SHOT_PLAN_MAX_OUTPUT_TOKENS,
    SHOT_PLAN_MAX_PROMPT_BYTES,
    ConfigOutOfRange,
    enforced_image_count,
    enforced_script_characters,
    expected_narration_seconds,
    expected_shot_count,
    search_ceiling,
    target_words,
    voice_speed,
)
from engine.production_units import limits_digest as unit_limits_digest
from engine.profiles.config import EffectiveConfig

__all__ = [
    "DEFAULT_PRICING",
    "ESTIMATOR_VERSION",
    "IMAGE_CENTS_PER_IMAGE",
    "MODEL_PRICES",
    "PRICING_VERSION",
    "PaidStage",
    "Pricing",
    "StageEstimate",
    "VOICE_CENTS_PER_CHAR",
    "WEB_SEARCH_CENTS",
    "estimate_stage_bounds",
    "factcheck_pass_cents",
    "image_cents",
    "limits_digest",
    "script_call_cents",
    "shot_plan_call_cents",
    "summarise_assumptions",
    "voice_cents",
]

#: Bumped whenever the shape of the estimate changes, independently of the
#: rates. A different formula over identical prices is a different estimate, so
#: it has to be able to stale a stored preview.
ESTIMATOR_VERSION = "2026-08-29.4"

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
PRICING_VERSION = "2026-08-29.4"

#: Characters per token for the scripts this product writes. Devanagari
#: tokenizes far denser than Latin -- often one or two characters per token
#: against roughly four for English. Used for the likely case only; the high
#: bound prices input by bytes, which no tokenizer can exceed.
SCRIPT_CHARS_PER_TOKEN = 2

#: A fact-check answers with one entry per claim, each carrying evidence and
#: sources, so its output runs several times the length of the script it read.
#: Likely-case only.
FACTCHECK_OUTPUT_MULTIPLE = 4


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
        """Canonical pricing content, for the fingerprint and the audit record."""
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
    """One production stage.

    `drivers` is creator-facing: the choices and quantities a person can act
    on. `limits` is internal: evidence for an audit, not language for a product
    surface.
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


def _max_continuations() -> int:
    from engine.llm import AnthropicLLM

    return AnthropicLLM.MAX_CONTINUATIONS


def limits_digest() -> dict[str, Any]:
    """Every limit and catalog input the estimate depends on."""
    return {
        **unit_limits_digest(),
        "max_stage_attempts": MAX_ATTEMPTS,
        "max_continuations": _max_continuations(),
        "retry_bounded_by_authorization": True,
    }


# --------------------------------------------------------------------------
# The enforced ceiling of one paid call, shared with the workers
# --------------------------------------------------------------------------


def _pricing(pricing: Pricing | None) -> Pricing:
    return pricing if pricing is not None else DEFAULT_PRICING


def _language_priced(rates: Pricing, stage: str) -> bool:
    """A model with no price entry cannot bound anything, priced rate or not."""
    return rates.prices(stage) and rates.model in MODEL_PRICES


def script_call_cents(pricing: Pricing | None = None) -> float | None:
    """The most one writing call may bill, from the limits the worker enforces."""
    rates = _pricing(pricing)
    if not _language_priced(rates, "script"):
        return None
    return call_ceiling_cents(
        rates.model,
        input_bytes=SCRIPT_MAX_PROMPT_BYTES,
        max_tokens=SCRIPT_MAX_OUTPUT_TOKENS,
    )


def shot_plan_call_cents(pricing: Pricing | None = None) -> float | None:
    rates = _pricing(pricing)
    if not _language_priced(rates, "shot_plan"):
        return None
    return call_ceiling_cents(
        rates.model,
        input_bytes=SHOT_PLAN_MAX_PROMPT_BYTES,
        max_tokens=SHOT_PLAN_MAX_OUTPUT_TOKENS,
    )


def factcheck_pass_cents(
    config: EffectiveConfig | Mapping[str, Any], pricing: Pricing | None = None
) -> float | None:
    """One whole fact-check pass, continuations and searches included.

    Retrieval decides its own iteration count, so the enforced unit is the
    spend of the pass rather than a token count. The transport stops before the
    request that would cross it -- but it can only do that when it knows what a
    request may bill, and a search tool with no documented `max_uses` makes
    that unknowable. Such a configuration leaves the stage unpriced rather than
    pretending the ceiling still holds.
    """
    rates = _pricing(pricing)
    if not _language_priced(rates, "factcheck"):
        return None
    try:
        search_ceiling(_raw(config))
    except ConfigOutOfRange:
        return None
    return FACTCHECK_MAX_PASS_CENTS


def voice_cents(characters: int, pricing: Pricing | None = None) -> float | None:
    rates = _pricing(pricing)
    if rates.voice_cents_per_char is None:
        return None
    return characters * rates.voice_cents_per_char


def image_cents(count: int, pricing: Pricing | None = None) -> float | None:
    rates = _pricing(pricing)
    if rates.image_cents_per_image is None:
        return None
    return count * rates.image_cents_per_image


# --------------------------------------------------------------------------
# Why a stage cannot be priced, in creator language
# --------------------------------------------------------------------------

NO_RATE_REASON = "There is no current price for this step."
UNBOUNDED_SEARCH_REASON = (
    "How much research this step may do is not limited yet, so the most it "
    "could cost cannot be worked out in advance."
)
INVALID_CONFIG_REASON = (
    "A production setting is outside the range this project accepts, so this "
    "step cannot be estimated."
)


def _raw(config: EffectiveConfig | Mapping[str, Any]) -> Mapping[str, Any]:
    return config.raw if isinstance(config, EffectiveConfig) else config


def _unpriced(
    key: str, *, reason: str, units: int = 0, unit: str = "",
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
    drivers: dict[str, Any], limits: dict[str, Any],
) -> StageEstimate:
    """Round to whole cents while keeping `low <= likely <= high`."""
    high_c = math.ceil(high)
    likely_c = min(high_c, math.ceil(likely))
    low_c = min(likely_c, math.floor(low))
    return StageEstimate(
        key=key, label=_STAGES[key].label,
        low_cents=max(0, low_c), likely_cents=max(0, likely_c),
        high_cents=max(0, high_c), units=units, unit=unit, priced=True,
        drivers=drivers, limits=limits,
    )


def _drivers(raw: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Creator-facing quantities, and whether the configuration was usable."""
    try:
        words = target_words(raw)
        speed = voice_speed(raw)
        narration_s = expected_narration_seconds(raw)
        shots = expected_shot_count(raw)
        enforced_chars = enforced_script_characters(raw)
        enforced_images = enforced_image_count(raw)
    except ConfigOutOfRange:
        return {}, False

    try:
        research = search_ceiling(raw)
    except ConfigOutOfRange:
        research = None
    return (
        {
            "target_words": words,
            "script_characters": words * CHARS_PER_WORD,
            "maximum_script_characters": enforced_chars,
            "estimated_narration_seconds": round(narration_s, 1),
            "planned_shots": shots,
            "maximum_images": enforced_images,
            "narration_speed": speed,
            "research_allowance": research,
        },
        True,
    )


def _prompt_tokens(raw: Mapping[str, Any], key: str) -> int:
    body = ((raw.get("prompts") or {}).get(key)) or ""
    if not isinstance(body, str):
        return 0
    return max(1, len(body) // SCRIPT_CHARS_PER_TOKEN)


def _language_typical_cents(
    rates: Pricing, *, input_tokens: int, output_tokens: int
) -> float:
    return token_cents(rates.model, input_tokens, output_tokens)


def estimate_stage_bounds(
    config: EffectiveConfig | Mapping[str, Any],
    brief: Mapping[str, Any] | None = None,
    *,
    pricing: Pricing = DEFAULT_PRICING,
) -> list[StageEstimate]:
    """Integer-cent low, likely, and high bounds for each paid stage.

    Pure, and free of any string sized by configuration. `low <= likely <=
    high` holds for every input, valid or not, because an unpriced stage
    contributes zero to all three.
    """
    raw = _raw(config)
    drivers, config_ok = _drivers(raw)
    invalid = None if config_ok else INVALID_CONFIG_REASON
    shared = {"enforced_units": list(ENFORCED_UNITS), "config_valid": config_ok}

    if not config_ok:
        return [
            _unpriced(stage.key, reason=invalid, limits=shared)
            for stage in PAID_STAGES
        ]

    return [
        _script_estimate(raw, pricing, drivers, shared),
        _factcheck_estimate(raw, pricing, drivers, shared),
        _voice_estimate(raw, pricing, drivers, shared),
        _shot_plan_estimate(raw, pricing, drivers, shared),
        _image_estimate(raw, pricing, drivers, shared),
        _render_estimate(pricing, shared),
    ]


def _script_estimate(raw, pricing, drivers, shared) -> StageEstimate:
    ceiling = script_call_cents(pricing)
    if ceiling is None:
        return _unpriced("script", reason=NO_RATE_REASON, drivers=drivers, limits=shared)
    typical = _language_typical_cents(
        pricing,
        input_tokens=_prompt_tokens(raw, "script"),
        output_tokens=max(1, drivers["script_characters"] // SCRIPT_CHARS_PER_TOKEN),
    )
    return _priced(
        "script",
        low=typical, likely=SCRIPT_PASSES * typical, high=SCRIPT_PASSES * ceiling,
        units=SCRIPT_PASSES, unit="writing passes", drivers=drivers,
        limits={
            **shared,
            "prompt_bytes": SCRIPT_MAX_PROMPT_BYTES,
            "output_tokens": SCRIPT_MAX_OUTPUT_TOKENS,
            "characters": drivers["maximum_script_characters"],
            "call_ceiling_cents": ceiling,
        },
    )


def _factcheck_estimate(raw, pricing, drivers, shared) -> StageEstimate:
    ceiling = factcheck_pass_cents(raw, pricing)
    if ceiling is None:
        reason = (
            NO_RATE_REASON
            if not _language_priced(pricing, "factcheck")
            else UNBOUNDED_SEARCH_REASON
        )
        return _unpriced("factcheck", reason=reason, drivers=drivers, limits=shared)
    script_tokens = max(1, drivers["script_characters"] // SCRIPT_CHARS_PER_TOKEN)
    typical = _language_typical_cents(
        pricing,
        input_tokens=_prompt_tokens(raw, "factcheck") + script_tokens,
        output_tokens=script_tokens * FACTCHECK_OUTPUT_MULTIPLE,
    ) + (drivers.get("research_allowance") or 0) * (pricing.web_search_cents or 0.0)
    return _priced(
        "factcheck",
        low=typical, likely=FACT_CHECK_PASSES * typical,
        high=FACT_CHECK_PASSES * ceiling,
        units=FACT_CHECK_PASSES, unit="checking passes", drivers=drivers,
        limits={
            **shared,
            "prompt_bytes": FACTCHECK_MAX_PROMPT_BYTES,
            "output_tokens": FACTCHECK_MAX_OUTPUT_TOKENS,
            "pass_ceiling_cents": ceiling,
        },
    )


def _voice_estimate(raw, pricing, drivers, shared) -> StageEstimate:
    high = voice_cents(drivers["maximum_script_characters"], pricing)
    if high is None:
        return _unpriced(
            "voice", reason=NO_RATE_REASON, units=drivers["script_characters"],
            unit="characters", drivers=drivers, limits=shared,
        )
    typical = voice_cents(drivers["script_characters"], pricing) or 0.0
    return _priced(
        "voice", low=typical, likely=typical, high=high,
        units=drivers["maximum_script_characters"], unit="characters",
        drivers=drivers,
        limits={**shared, "characters": drivers["maximum_script_characters"]},
    )


def _shot_plan_estimate(raw, pricing, drivers, shared) -> StageEstimate:
    ceiling = shot_plan_call_cents(pricing)
    if ceiling is None:
        return _unpriced("shot_plan", reason=NO_RATE_REASON, drivers=drivers, limits=shared)
    typical = _language_typical_cents(
        pricing,
        input_tokens=_prompt_tokens(raw, "shot_plan")
        + max(1, drivers["script_characters"] // SCRIPT_CHARS_PER_TOKEN),
        output_tokens=max(1, drivers["planned_shots"] * 100 // SCRIPT_CHARS_PER_TOKEN),
    )
    return _priced(
        "shot_plan", low=typical, likely=typical, high=ceiling,
        units=1, unit="planning passes", drivers=drivers,
        limits={
            **shared,
            "prompt_bytes": SHOT_PLAN_MAX_PROMPT_BYTES,
            "output_tokens": SHOT_PLAN_MAX_OUTPUT_TOKENS,
            "call_ceiling_cents": ceiling,
        },
    )


def _image_estimate(raw, pricing, drivers, shared) -> StageEstimate:
    high = image_cents(drivers["maximum_images"], pricing)
    if high is None:
        return _unpriced(
            "image", reason=NO_RATE_REASON, units=drivers["planned_shots"],
            unit="images", drivers=drivers, limits=shared,
        )
    typical = image_cents(drivers["planned_shots"], pricing) or 0.0
    return _priced(
        "image", low=typical, likely=typical, high=high,
        units=drivers["maximum_images"], unit="images", drivers=drivers,
        limits={**shared, "images": drivers["maximum_images"]},
    )


def _render_estimate(pricing, shared) -> StageEstimate:
    if not pricing.prices("render"):
        return _unpriced("render", reason=NO_RATE_REASON, units=1, unit="renders")
    return StageEstimate(
        key="render", label=_STAGES["render"].label,
        low_cents=0, likely_cents=0, high_cents=0,
        units=1, unit="renders", priced=True, drivers={},
        limits={**shared, "max_stage_attempts": MAX_ATTEMPTS},
    )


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
    production = raw.get("production") or {}
    drivers, config_ok = _drivers(raw)
    return {
        **drivers,
        "configuration_valid": config_ok,
        "revisions_covered": REVISION_PASSES,
        "language_pack": brief.get("language_pack") or production.get("language_pack"),
        "recipe_key": brief.get("recipe_key") or production.get("recipe_key"),
        "pricing_version": pricing.version,
    }
