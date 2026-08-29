"""Deterministic cost bounds for a production nobody has started yet.

Every price here is the price the ledger charges. The constants are defined in
this module and imported by the workers rather than duplicated, because an
estimate that disagrees with the charge is worse than no estimate: a creator
authorizes a maximum against these numbers.

A stage is priced only when something actually enforces a ceiling on what it
can spend. Nothing in this module estimates a provider bill in order to bound
one: an approximation of a bill is not a limit, and an authorization built on
one is not an authorization.

Today that leaves every paid stage unpriced. The language stages have no
enforced retry, revision, or server-tool iteration count; the narration has no
enforced script length; the image count follows that same unbounded narration.
Until those units are enforced, the stages report that they cannot be priced,
which blocks a start rather than inviting a creator to approve an unknown.

An unpriced stage is not a free stage. It contributes nothing to the totals and
is reported by name and reason.

Nothing in this module performs I/O.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from engine.llm import MODEL_PRICES, WEB_SEARCH_CENTS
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
#: billed per character, and Devanagari runs longer per word than Latin. Used
#: to describe a likely size, never to bound one.
CHARS_PER_WORD = 6

#: Accepted ranges for the numbers a configuration may supply. A value outside
#: its range is reported, not clamped silently and not used: it usually means a
#: mistake, and a preview built on it would describe a production nobody
#: intended. Sizes are never turned into strings, so an absurd number costs
#: arithmetic rather than memory.
NUMERIC_RANGES: dict[str, tuple[float, float]] = {
    "target_words": (1, 20_000),
    "shots_per_minute": (0.1, 600.0),
    "voice_speed": (0.05, 10.0),
    "search_max_uses": (0, 1_000),
}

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


class ConfigOutOfRange(Exception):
    """A configured number is missing, malformed, or outside its accepted range."""


def limits_digest() -> dict[str, Any]:
    """Every limit and catalog input the estimate depends on.

    Fingerprinted, so changing one stales a stored preview rather than
    silently changing what a start may spend.
    """
    return {
        "max_stage_attempts": MAX_STAGE_ATTEMPTS,
        "max_continuations": _max_continuations(),
        "fact_check_passes": FACT_CHECK_PASSES,
        "revision_passes": REVISION_PASSES,
        "chars_per_word": CHARS_PER_WORD,
        "word_tolerance": WORD_TOLERANCE,
        "words_per_minute_slow": WORDS_PER_MINUTE_SLOW,
        "words_per_minute_typical": WORDS_PER_MINUTE_TYPICAL,
        "numeric_ranges": {
            name: list(bounds) for name, bounds in sorted(NUMERIC_RANGES.items())
        },
        "enforced_units": ENFORCED_UNITS,
    }


def _max_continuations() -> int:
    from engine.llm import AnthropicLLM

    return AnthropicLLM.MAX_CONTINUATIONS


#: Units a bound could legitimately be built on today. Empty on purpose: no
#: retry, revision, server-tool iteration, script length, or image count is
#: enforced anywhere yet. Fingerprinted, so the day one becomes enforced every
#: stored preview goes stale.
ENFORCED_UNITS: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# Reading the configuration
# --------------------------------------------------------------------------


def _raw(config: EffectiveConfig | Mapping[str, Any]) -> Mapping[str, Any]:
    return config.raw if isinstance(config, EffectiveConfig) else config


def _in_range(value: Any, name: str, default: float | None = None) -> float:
    """A configured number, or `ConfigOutOfRange` if it cannot be trusted.

    Absent falls back to the default. Present-but-wrong does not: a malformed
    or out-of-range value is a mistake to report, and substituting a plausible
    number for it would hide the mistake behind a confident estimate.
    """
    low, high = NUMERIC_RANGES[name]
    if value is None:
        if default is None:
            raise ConfigOutOfRange(name)
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigOutOfRange(name) from None
    if not math.isfinite(number) or number < low or number > high:
        raise ConfigOutOfRange(name)
    return number


def _target_words(raw: Mapping[str, Any]) -> int:
    prompts = raw.get("prompts") or {}
    return int(_in_range(prompts.get("target_words"), "target_words", default=130))


def _voice_speed(raw: Mapping[str, Any]) -> float:
    settings = (raw.get("voice") or {}).get("settings") or {}
    return _in_range(settings.get("speed"), "voice_speed", default=1.0)


def _shots_per_minute(raw: Mapping[str, Any]) -> float:
    visual = raw.get("visual") or {}
    return _in_range(visual.get("shots_per_minute"), "shots_per_minute", default=11.0)


def _shot_count(duration_s: float, shots_per_minute: float) -> int:
    """Deliberately the same expression as `ken_burns.plan_shots`."""
    return max(1, round(duration_s / 60.0 * shots_per_minute))


def _narration_seconds(words: int, *, wpm: float, speed: float) -> float:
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
            raise ConfigOutOfRange("search_max_uses")
        total += int(_in_range(max_uses, "search_max_uses"))
    return total


# --------------------------------------------------------------------------
# Why a stage cannot be priced, in creator language
# --------------------------------------------------------------------------

UNENFORCED_LIMIT_REASON = (
    "How much work this step may repeat is not limited yet, so the most it "
    "could cost cannot be worked out in advance."
)
UNBOUNDED_SCRIPT_REASON = (
    "The finished script has no length limit yet, so the most this could cost "
    "cannot be worked out in advance."
)
UNBOUNDED_NARRATION_REASON = (
    "The number of images depends on how long the narration runs, and that has "
    "no length limit yet."
)
NO_RATE_REASON = "There is no current price for this step."
INVALID_CONFIG_REASON = (
    "A production setting is outside the range this project accepts, so this "
    "step cannot be estimated."
)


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


def _drivers(raw: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Creator-facing quantities, and whether the configuration was usable.

    Every quantity is arithmetic over validated numbers. Nothing here builds a
    string from a configured size.
    """
    try:
        words = _target_words(raw)
        speed = _voice_speed(raw)
        density = _shots_per_minute(raw)
    except ConfigOutOfRange:
        return {}, False

    narration_s = _narration_seconds(words, wpm=WORDS_PER_MINUTE_TYPICAL, speed=speed)
    try:
        research = _search_ceiling(raw)
    except ConfigOutOfRange:
        research = None
    return (
        {
            "target_words": words,
            "script_characters": words * CHARS_PER_WORD,
            "estimated_narration_seconds": round(narration_s, 1),
            "planned_shots": _shot_count(narration_s, density),
            "narration_speed": speed,
            "research_allowance": research,
        },
        True,
    )


def estimate_stage_bounds(
    config: EffectiveConfig | Mapping[str, Any],
    brief: Mapping[str, Any] | None = None,
    *,
    pricing: Pricing = DEFAULT_PRICING,
) -> list[StageEstimate]:
    """Integer-cent low, likely, and high bounds for each paid stage.

    Pure, and free of any string sized by configuration. Every paid stage is
    currently unpriced: see the module docstring for which units are not
    enforced. `low <= likely <= high` holds for every input, valid or not,
    because an unpriced stage contributes zero to all three.
    """
    raw = _raw(config)
    drivers, config_ok = _drivers(raw)
    invalid = None if config_ok else INVALID_CONFIG_REASON

    limits = {"enforced_units": ENFORCED_UNITS, "config_valid": config_ok}
    estimates: list[StageEstimate] = []

    for key in ("script", "factcheck", "shot_plan"):
        # Nothing enforces how many times these run, how far a server-side tool
        # may iterate, or what a cached prefix is billed at. Pricing them would
        # mean modelling a provider's bill, which is an approximation, and an
        # approximation cannot be an authorization ceiling.
        reason = invalid or (
            NO_RATE_REASON if not pricing.prices(key) else UNENFORCED_LIMIT_REASON
        )
        estimates.append(
            _unpriced(key, reason=reason, unit="steps", drivers=drivers, limits=limits)
        )

    estimates.append(
        _unpriced(
            "voice",
            reason=invalid or (
                NO_RATE_REASON if not pricing.prices("voice") else UNBOUNDED_SCRIPT_REASON
            ),
            units=drivers.get("script_characters", 0), unit="characters",
            drivers=drivers, limits={**limits, "script_length_enforced": False},
        )
    )
    estimates.append(
        _unpriced(
            "image",
            reason=invalid or (
                NO_RATE_REASON if not pricing.prices("image") else UNBOUNDED_NARRATION_REASON
            ),
            units=drivers.get("planned_shots", 0), unit="images",
            drivers=drivers, limits={**limits, "narration_length_enforced": False},
        )
    )

    # Assembly runs locally and calls no provider, so zero is a real price.
    if pricing.prices("render"):
        estimates.append(
            StageEstimate(
                key="render", label=_STAGES["render"].label,
                low_cents=0, likely_cents=0, high_cents=0,
                units=1, unit="renders", priced=True, drivers={},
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
