"""Pure, creator-facing production brief validation."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from engine import schema
from engine.briefs.options import LANGUAGE_PACKS, RECIPES
from engine.profiles.config import EffectiveConfig, ProfileError
from engine.profiles.projection import reject_internal_paths
from engine.profiles.validate import (
    MediaProfileError,
    validate_effective,
    validate_non_media_effective,
)

_LANGUAGE_KEYS = frozenset(item["key"] for item in LANGUAGE_PACKS)
_RECIPE_KEYS = frozenset(item["key"] for item in RECIPES)
_SCRIPT_PRESENTATIONS = {
    "hindi": frozenset({"devanagari", "mixed"}),
    "hinglish": frozenset({"roman", "mixed"}),
}
_MULTILINGUAL_VOICE_MODELS = frozenset({"eleven_multilingual_v2"})
_RECIPE_STREAMS = {"illustrated_documentary": frozenset(schema.PRODUCIBLE_STREAM_KEYS)}
_REFERENCE_INTENTS = {
    "inspiration_only": frozenset({"creator_declared", "licensed", "public_domain"}),
    "creator_owned": frozenset({"creator_declared"}),
    "licensed": frozenset({"licensed"}),
    "public_domain": frozenset({"public_domain"}),
    "rights_review_required": frozenset(),
}


@dataclass(frozen=True)
class BriefProblem:
    code: str
    field: str
    message: str
    recovery: str


@dataclass(frozen=True)
class DraftValidationContext:
    """Already-resolved facts needed to decide whether a draft can start."""

    member: bool
    project_active: bool
    project_id: str | None
    stream_key: str | None
    streams: Sequence[Mapping[str, Any]]
    connection: Mapping[str, Any] | None
    brief: Mapping[str, Any] | None
    effective_config: EffectiveConfig | Mapping[str, Any] | None
    connection_project_matches: bool | None = None
    profile_override: Mapping[str, Any] | None = None
    references: Sequence[Mapping[str, Any]] = ()
    approval_policy: Mapping[str, Any] | None = None
    approval_safeguards_preserved: bool = True
    preview: Mapping[str, Any] | None = None
    max_authorized_cost_cents: int | None = None
    item_cost_limit_cents: int | None = None
    project_cost_limit_cents: int | None = None
    budget_remaining_cents: int | None = None
    budget_allows_start: bool = True
    already_started: bool = False

    def with_language(self, language_pack: str | None) -> DraftValidationContext:
        brief = dict(self.brief) if isinstance(self.brief, Mapping) else {}
        brief["language_pack"] = language_pack
        return replace(self, brief=brief)

    def with_missing_intent_and_unverified_account(self) -> DraftValidationContext:
        brief = dict(self.brief) if isinstance(self.brief, Mapping) else {}
        brief.pop("core_idea", None)
        brief.pop("existing_script", None)
        brief.pop("script", None)
        connection = dict(self.connection) if isinstance(self.connection, Mapping) else {}
        connection["verified_at"] = None
        return replace(self, brief=brief, connection=connection)


def validate_draft(context: DraftValidationContext) -> list[BriefProblem]:
    """Return every independent, creator-actionable start blocker."""
    problems: list[BriefProblem] = []
    production = _effective_production(context)
    _validate_membership(context, problems)
    _validate_project(context, problems)
    stream_ready = _validate_stream(context, problems)
    _validate_connection(context, problems)
    _validate_intent(context, problems)
    language = _validate_production(production, problems)
    _validate_profile(context, problems)
    _validate_media(context, production, language, stream_ready, problems)
    _validate_references(context, problems)
    _validate_approval(context, problems)
    _validate_preview_and_cost(context, problems)
    if context.already_started:
        problems.append(
            _problem(
                "draft.already_started",
                "draft",
                "This draft has already started a production.",
                "Already started",
            )
        )
    return problems


def _validate_membership(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if context.member is not True:
        problems.append(
            _problem(
                "project.membership_required",
                "project",
                "You no longer have access to this project.",
                "Choose an accessible project",
            )
        )


def _validate_project(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if context.project_active is not True:
        problems.append(
            _problem(
                "project.inactive",
                "project",
                "This project is not active for new productions.",
                "Reactivate the project",
            )
        )
    if not _meaningful(context.project_id):
        problems.append(
            _problem(
                "project.context_invalid",
                "project",
                "The project context needs attention before starting.",
                "Choose an accessible project",
            )
        )


def _validate_stream(context: DraftValidationContext, problems: list[BriefProblem]) -> bool:
    if not context.stream_key:
        problems.append(
            _problem(
                "destination.stream_required",
                "stream_key",
                "Choose a destination format before starting.",
                "Choose a destination",
            )
        )
        return False
    streams = _sequence_or_none(context.streams)
    if streams is None:
        problems.append(
            _problem(
                "destination.streams_invalid",
                "stream_key",
                "Destination formats need attention before starting.",
                "Choose a destination",
            )
        )
        return False
    stream = next(
        (
            item
            for item in streams
            if isinstance(item, Mapping)
            and item.get("key") == context.stream_key
            and item.get("project_id") == context.project_id
        ),
        None,
    )
    if stream is None:
        problems.append(
            _problem(
                "destination.stream_unavailable",
                "stream_key",
                "Choose a destination format available to this project.",
                "Choose a destination",
            )
        )
        return False
    elif stream.get("enabled") is not True:
        problems.append(
            _problem(
                "destination.stream_disabled",
                "stream_key",
                "This destination format is turned off.",
                "Choose an enabled destination",
            )
        )
        return False
    elif context.stream_key not in schema.PRODUCIBLE_STREAM_KEYS:
        problems.append(
            _problem(
                "destination.stream_unsupported",
                "stream_key",
                "This destination format cannot be produced yet.",
                "Choose a destination",
            )
        )
        return False
    return True


def _validate_connection(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    connection = context.connection
    if not isinstance(connection, Mapping) or connection.get("status") != "connected":
        problems.append(
            _problem(
                "destination.account_unavailable",
                "destination",
                "Connect the destination account before starting.",
                "Reconnect account",
            )
        )
        return
    verified_at = _verification_timestamp(connection.get("verified_at"))
    if verified_at == "missing":
        problems.append(
            _problem(
                "destination.account_unverified",
                "destination",
                "Verify the destination account before starting.",
                "Reconnect account",
            )
        )
    elif verified_at == "invalid":
        problems.append(
            _problem(
                "destination.account_verification_invalid",
                "destination",
                "Reconnect the destination account before starting.",
                "Reconnect account",
            )
        )
    project_match = context.connection_project_matches
    if project_match is not None and not isinstance(project_match, bool):
        problems.append(
            _problem(
                "destination.account_project_invalid",
                "destination",
                "Reconnect the destination account before starting.",
                "Reconnect account",
            )
        )
    elif (
        ("project_id" in connection and connection.get("project_id") != context.project_id)
        or project_match is False
        or not _meaningful(context.project_id)
        or (project_match is None and "project_id" not in connection)
    ):
        problems.append(
            _problem(
                "destination.account_project_mismatch",
                "destination",
                "Connect an account for this project before starting.",
                "Reconnect account",
            )
        )
    stream_platform = _stream_platform(context.stream_key)
    if stream_platform is None or connection.get("platform") != stream_platform:
        problems.append(
            _problem(
                "destination.account_platform_mismatch",
                "destination",
                "Connect the account for the selected destination.",
                "Reconnect account",
            )
        )
    expiry = _parse_expiry(connection.get("expires_at"))
    if expiry == "invalid":
        problems.append(
            _problem(
                "destination.account_expiry_invalid",
                "destination",
                "Reconnect the destination account before starting.",
                "Reconnect account",
            )
        )
    elif isinstance(expiry, dt.datetime) and expiry <= dt.datetime.now(dt.timezone.utc):
        problems.append(
            _problem(
                "destination.account_expired",
                "destination",
                "The destination account connection has expired.",
                "Reconnect account",
            )
        )


def _validate_intent(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if context.brief is None:
        brief: Mapping[str, Any] = {}
    elif not isinstance(context.brief, Mapping):
        problems.append(
            _problem(
                "brief.invalid",
                "brief",
                "The production brief needs attention before starting.",
                "Describe the video",
            )
        )
        return
    else:
        brief = context.brief
    if not _meaningful(brief.get("core_idea")) and not _meaningful(
        brief.get("existing_script") or brief.get("script")
    ):
        problems.append(
            _problem(
                "brief.intent_required",
                "core_idea",
                "Add an idea or an existing script before starting.",
                "Describe the video",
            )
        )


def _validate_production(production: Mapping[str, Any], problems: list[BriefProblem]) -> str | None:
    language = production.get("language_pack")
    if language is None or not _meaningful(language):
        problems.append(
            _problem(
                "brief.language_required",
                "language_pack",
                "Choose Hindi or Hinglish before starting.",
                "Choose a language",
            )
        )
        language = None
    elif language not in _LANGUAGE_KEYS:
        problems.append(
            _problem(
                "brief.language_unsupported",
                "language_pack",
                "Choose a supported language pack for this production.",
                "Choose a language",
            )
        )
        language = None

    register = production.get("register")
    if not _meaningful(register):
        problems.append(
            _problem(
                "production.register_required",
                "register",
                "Add a narrator register before starting.",
                "Adjust production settings",
            )
        )

    presentation = production.get("script_presentation")
    if language is not None and presentation not in _SCRIPT_PRESENTATIONS[language]:
        problems.append(
            _problem(
                "captions.script_presentation_unsupported",
                "script_presentation",
                "Choose a script presentation supported by this language.",
                "Adjust script presentation",
            )
        )

    recipe = production.get("recipe_key")
    if not _meaningful(recipe):
        problems.append(
            _problem(
                "production.recipe_required",
                "recipe_key",
                "Choose a production recipe before starting.",
                "Choose a recipe",
            )
        )
    elif recipe not in _RECIPE_KEYS:
        problems.append(
            _problem(
                "production.recipe_unsupported",
                "recipe_key",
                "Choose a production recipe that is available now.",
                "Choose a recipe",
            )
        )

    if not _positive_int(production.get("target_duration_s")):
        problems.append(
            _problem(
                "production.duration_invalid",
                "target_duration_s",
                "Choose a positive target duration before starting.",
                "Adjust production settings",
            )
        )
    if not isinstance(production.get("hook_enabled"), bool):
        problems.append(
            _problem(
                "production.hook_invalid",
                "hook_enabled",
                "Choose whether this production uses a hook.",
                "Adjust production settings",
            )
        )
    return language


def _validate_profile(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if context.profile_override is not None:
        try:
            if not isinstance(context.profile_override, Mapping):
                raise TypeError("profile override must be an object")
            reject_internal_paths(dict(context.profile_override))
        except (ProfileError, TypeError, ValueError, AttributeError):
            problems.append(
                _problem(
                    "production.override_invalid",
                    "profile_override",
                    "One of the production settings cannot be changed here.",
                    "Adjust production settings",
                )
            )
    raw = _raw_config(context.effective_config)
    if raw is None:
        problems.append(
            _problem(
                "production.configuration_unavailable",
                "production",
                "The production settings are unavailable.",
                "Refresh production settings",
            )
        )
        return
    try:
        validate_effective(raw)
    except MediaProfileError:
        try:
            validate_non_media_effective(raw)
        except (ProfileError, TypeError, KeyError, AttributeError):
            _append_configuration_problem(problems)
    except (ProfileError, TypeError, KeyError, AttributeError):
        _append_configuration_problem(problems)


def _append_configuration_problem(problems: list[BriefProblem]) -> None:
    problems.append(
        _problem(
            "production.configuration_invalid",
            "production",
            "The production settings need attention before starting.",
            "Review production settings",
        )
    )


def _validate_media(
    context: DraftValidationContext,
    production: Mapping[str, Any],
    language: str | None,
    stream_ready: bool,
    problems: list[BriefProblem],
) -> None:
    raw = _raw_config(context.effective_config)
    if not isinstance(raw, Mapping):
        return
    voice = raw.get("voice")
    model_id = voice.get("model_id") if isinstance(voice, Mapping) else None
    if language is not None and model_id not in _MULTILINGUAL_VOICE_MODELS:
        problems.append(
            _problem(
                "voice.language_unsupported",
                "language_pack",
                "The inherited narrator does not support this language.",
                "Choose a compatible narrator",
            )
        )
    render = raw.get("render")
    captions = render.get("captions") if isinstance(render, Mapping) else None
    if not _valid_captions(captions):
        problems.append(
            _problem(
                "captions.configuration_invalid",
                "script_presentation",
                "The inherited caption treatment needs attention.",
                "Adjust script presentation",
            )
        )
    music = render.get("music") if isinstance(render, Mapping) else None
    if not _valid_music(music):
        problems.append(
            _problem(
                "music.configuration_invalid",
                "music",
                "The inherited music treatment needs attention.",
                "Adjust production settings",
            )
        )
    recipe = production.get("recipe_key")
    if (
        stream_ready
        and recipe in _RECIPE_STREAMS
        and context.stream_key not in _RECIPE_STREAMS[recipe]
    ):
        problems.append(
            _problem(
                "production.recipe_stream_incompatible",
                "recipe_key",
                "Choose a recipe compatible with the destination.",
                "Choose a recipe",
            )
        )


def _validate_references(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    references = _sequence_or_none(context.references)
    if references is None:
        problems.append(
            _rights_problem(
                "references.invalid", "Source declarations need attention before starting."
            )
        )
        return
    for reference in references:
        if not isinstance(reference, Mapping):
            problems.append(
                _rights_problem(
                    "references.declaration_invalid", "A source rights declaration needs attention."
                )
            )
            continue
        intent = reference.get("intended_use")
        if reference.get("source_kind") not in schema.DRAFT_REFERENCE_SOURCE_KINDS:
            problems.append(
                _rights_problem(
                    "references.declaration_invalid", "A source rights declaration needs attention."
                )
            )
        if not _has_provenance(reference):
            problems.append(
                _rights_problem(
                    "references.provenance_required",
                    "Record where this source came from before starting.",
                )
            )
        _validate_reference_booleans(reference, problems)
        if intent == "rights_review_required":
            problems.append(
                _rights_problem(
                    "references.rights_review_required",
                    "A reference needs a rights decision before production can start.",
                )
            )
            continue
        if intent not in _REFERENCE_INTENTS:
            problems.append(
                _rights_problem(
                    "references.intent_unsupported",
                    "Choose a supported source use before starting.",
                )
            )
            continue
        if reference.get("rights_status") not in _REFERENCE_INTENTS[intent]:
            problems.append(
                _rights_problem(
                    "references.rights_status_invalid",
                    "Record rights information that matches this source use.",
                )
            )
        may_publish = reference.get("may_publish")
        if intent == "inspiration_only" and may_publish is True:
            problems.append(
                _rights_problem(
                    "references.publish_not_allowed",
                    "Inspiration-only sources cannot be used as publication assets.",
                )
            )


def _validate_approval(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if context.approval_policy is None:
        policy: Mapping[str, Any] = {}
    elif not isinstance(context.approval_policy, Mapping):
        problems.append(
            _problem(
                "approval.policy_invalid",
                "approval_policy",
                "Approval settings need attention before starting.",
                "Review approvals",
            )
        )
        return
    else:
        policy = context.approval_policy
    values = (context.approval_safeguards_preserved, policy.get("safeguards_preserved", True))
    if not all(isinstance(value, bool) for value in values):
        problems.append(
            _problem(
                "approval.safeguards_invalid",
                "approval_policy",
                "Approval safeguards need attention before starting.",
                "Review approvals",
            )
        )
    elif not all(values):
        problems.append(
            _problem(
                "approval.safeguards_required",
                "approval_policy",
                "Approval settings must keep required safety checks.",
                "Review approvals",
            )
        )


def _validate_reference_booleans(
    reference: Mapping[str, Any], problems: list[BriefProblem]
) -> None:
    values = (reference.get("attribution_required"), reference.get("may_publish"))
    if any(value is not None and not isinstance(value, bool) for value in values):
        problems.append(
            _rights_problem(
                "references.declaration_invalid", "A source rights declaration needs attention."
            )
        )
    if reference.get("attribution_required") is True and not _meaningful(
        reference.get("attribution")
    ):
        problems.append(
            _rights_problem(
                "references.attribution_required",
                "Add the required source attribution before starting.",
            )
        )


def _validate_preview_and_cost(
    context: DraftValidationContext, problems: list[BriefProblem]
) -> None:
    preview = context.preview
    high = None
    if preview is None:
        problems.append(
            _problem(
                "preview.required",
                "preview",
                "Create a current cost preview before starting.",
                "Refresh preview",
            )
        )
    elif not isinstance(preview, Mapping) or not _valid_preview(preview):
        problems.append(
            _problem(
                "preview.invalid",
                "preview",
                "Refresh the cost preview before starting.",
                "Refresh preview",
            )
        )
    elif preview.get("fresh") is not True:
        problems.append(
            _problem(
                "preview.stale",
                "preview",
                "Refresh the preview after recent changes.",
                "Refresh preview",
            )
        )
        high = preview["high_cents"]
        if preview.get("unpriced_stages"):
            problems.append(
                _problem(
                    "cost.unpriced_stage",
                    "preview",
                    "All paid production stages need a price.",
                    "Adjust cost",
                )
            )
    else:
        high = preview["high_cents"]
        if preview.get("unpriced_stages"):
            problems.append(
                _problem(
                    "cost.unpriced_stage",
                    "preview",
                    "All paid production stages need a price.",
                    "Adjust cost",
                )
            )
    _validate_cost_limit(
        value=context.max_authorized_cost_cents,
        high=high,
        missing_code="cost.authorization_required",
        invalid_code="cost.authorization_invalid",
        exceeded_code="cost.authorization_exceeded",
        field="max_authorized_cost_cents",
        problems=problems,
    )
    _validate_cost_limit(
        value=context.item_cost_limit_cents,
        high=high,
        missing_code=None,
        invalid_code="cost.item_limit_invalid",
        exceeded_code="cost.item_limit_exceeded",
        field="item_cost_limit_cents",
        problems=problems,
    )
    _validate_cost_limit(
        value=context.project_cost_limit_cents,
        high=high,
        missing_code=None,
        invalid_code="cost.project_limit_invalid",
        exceeded_code="cost.project_limit_exceeded",
        field="project_cost_limit_cents",
        problems=problems,
    )
    _validate_budget_limit(context, high, problems)


def _validate_cost_limit(
    *,
    value: Any,
    high: int | None,
    missing_code: str | None,
    invalid_code: str,
    exceeded_code: str,
    field: str,
    problems: list[BriefProblem],
) -> None:
    if value is None:
        if missing_code:
            problems.append(
                _problem(
                    missing_code, field, "Authorize a maximum cost before starting.", "Adjust cost"
                )
            )
    elif not _non_negative_cents(value):
        problems.append(
            _problem(
                invalid_code, field, "Use a non-negative whole-cent cost limit.", "Adjust cost"
            )
        )
    elif high is not None and high > value:
        problems.append(
            _problem(
                exceeded_code, field, "The preview is higher than this cost limit.", "Adjust cost"
            )
        )


def _validate_budget_limit(
    context: DraftValidationContext, high: int | None, problems: list[BriefProblem]
) -> None:
    remaining = context.budget_remaining_cents
    if remaining is not None and not _non_negative_cents(remaining):
        problems.append(
            _problem(
                "budget.limit_invalid",
                "budget",
                "The available budget needs attention.",
                "Adjust cost",
            )
        )
    elif remaining is not None and high is not None and high > remaining:
        problems.append(
            _problem(
                "budget.limit_exceeded",
                "budget",
                "The preview is higher than the available budget.",
                "Adjust cost",
            )
        )
    if context.budget_allows_start is not True:
        problems.append(
            _problem(
                "budget.start_unavailable",
                "budget",
                "This project cannot begin new paid work right now.",
                "Adjust cost",
            )
        )


def _effective_production(context: DraftValidationContext) -> dict[str, Any]:
    raw = _raw_config(context.effective_config)
    defaults = raw.get("production") if isinstance(raw, Mapping) else None
    production = dict(defaults) if isinstance(defaults, Mapping) else {}
    for source in (context.brief, _override_production(context.profile_override)):
        if isinstance(source, Mapping):
            for key in (
                "language_pack",
                "register",
                "script_presentation",
                "recipe_key",
                "target_duration_s",
                "hook_enabled",
            ):
                if key in source:
                    production[key] = source[key]
    return production


def _override_production(override: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if not isinstance(override, Mapping):
        return None
    production = override.get("production")
    return production if isinstance(production, Mapping) else None


def _raw_config(config: EffectiveConfig | Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if isinstance(config, EffectiveConfig):
        return config.raw
    return config if isinstance(config, Mapping) else None


def _stream_platform(stream_key: str | None) -> str | None:
    if not isinstance(stream_key, str):
        return None
    for platform, keys in schema.STREAM_KEYS_BY_PLATFORM.items():
        if stream_key in keys:
            return platform
    return None


def _parse_expiry(value: Any) -> dt.datetime | str | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return "invalid"
    else:
        return "invalid"
    if parsed.tzinfo is None:
        return "invalid"
    return parsed.astimezone(dt.timezone.utc)


def _verification_timestamp(value: Any) -> dt.datetime | str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return "missing"
    parsed = _parse_expiry(value)
    return "invalid" if parsed == "invalid" or parsed is None else parsed


def _sequence_or_none(value: Any) -> Sequence[Any] | None:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return value
    return None


def _valid_preview(preview: Mapping[str, Any]) -> bool:
    cents = (preview.get("low_cents"), preview.get("likely_cents"), preview.get("high_cents"))
    stages = preview.get("unpriced_stages", [])
    return (
        isinstance(preview.get("fresh"), bool)
        and all(_non_negative_cents(value) for value in cents)
        and cents[0] <= cents[1] <= cents[2]
        and isinstance(stages, Sequence)
        and not isinstance(stages, (str, bytes))
    )


def _valid_captions(captions: Any) -> bool:
    if not isinstance(captions, Mapping):
        return False
    size = captions.get("size_px")
    safe_area = captions.get("safe_area_bottom_pct")
    return _positive_int(size) and _finite_number(safe_area) and 0 <= safe_area < 100


def _valid_music(music: Any) -> bool:
    if not isinstance(music, Mapping) or not isinstance(music.get("enabled"), bool):
        return False
    return _finite_number(music.get("gain_db"))


def _has_provenance(reference: Mapping[str, Any]) -> bool:
    return _meaningful(reference.get("source_value")) or _meaningful(reference.get("storage_uri"))


def _rights_problem(code: str, message: str) -> BriefProblem:
    return _problem(code, "references", message, "Review source rights")


def _meaningful(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _non_negative_cents(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _problem(code: str, field: str, message: str, recovery: str) -> BriefProblem:
    return BriefProblem(code=code, field=field, message=message, recovery=recovery)
