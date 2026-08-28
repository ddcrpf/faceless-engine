"""Pure, creator-facing production brief validation."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from engine.briefs.options import LANGUAGE_PACKS, RECIPES
from engine.profiles.config import EffectiveConfig, ProfileError
from engine.profiles.projection import reject_internal_paths
from engine.profiles.validate import validate_effective

_LANGUAGE_KEYS = frozenset(item["key"] for item in LANGUAGE_PACKS)
_RECIPE_KEYS = frozenset(item["key"] for item in RECIPES)
_SCRIPT_PRESENTATIONS = {
    "hindi": frozenset({"devanagari", "mixed"}),
    "hinglish": frozenset({"roman", "mixed"}),
}
_MULTILINGUAL_VOICE_MODELS = frozenset({"eleven_multilingual_v2"})


@dataclass(frozen=True)
class BriefProblem:
    code: str
    field: str
    message: str
    recovery: str


@dataclass(frozen=True)
class DraftValidationContext:
    """All already-resolved facts needed to decide whether a draft can start.

    Collecting facts belongs to a service layer. Keeping this value-only lets
    save, options, validation, and previews remain free of provider work.
    """

    member: bool
    project_active: bool
    project_id: str | None
    stream_key: str | None
    streams: Sequence[Mapping[str, Any]]
    connection: Mapping[str, Any] | None
    brief: Mapping[str, Any] | None
    effective_config: EffectiveConfig | Mapping[str, Any] | None
    profile_override: Mapping[str, Any] | None = None
    references: Sequence[Mapping[str, Any]] = ()
    approval_policy: Mapping[str, Any] | None = None
    approval_safeguards_preserved: bool = True
    preview: Mapping[str, Any] | None = None
    max_authorized_cost_cents: int | None = None
    project_cost_limit_cents: int | None = None
    budget_allows_start: bool = True
    already_started: bool = False

    def with_language(self, language_pack: str | None) -> DraftValidationContext:
        brief = dict(self.brief or {})
        if language_pack is None:
            brief.pop("language_pack", None)
        else:
            brief["language_pack"] = language_pack
        return replace(self, brief=brief)

    def with_missing_intent_and_unverified_account(self) -> DraftValidationContext:
        brief = dict(self.brief or {})
        brief.pop("core_idea", None)
        brief.pop("existing_script", None)
        brief.pop("script", None)
        connection = dict(self.connection or {})
        connection["verified_at"] = None
        return replace(self, brief=brief, connection=connection)


def validate_draft(context: DraftValidationContext) -> list[BriefProblem]:
    """Return every independent, creator-actionable start blocker."""
    problems: list[BriefProblem] = []
    _validate_membership(context, problems)
    _validate_project(context, problems)
    _validate_stream(context, problems)
    _validate_connection(context, problems)
    language = _validate_brief(context, problems)
    _validate_profile(context, problems)
    _validate_recipe(context, problems)
    _validate_media(context, language, problems)
    _validate_references(context, problems)
    _validate_approval(context, problems)
    _validate_preview_and_cost(context, problems)
    if context.already_started:
        problems.append(_problem(
            "draft.already_started", "draft", "This draft has already started a production.",
            "Already started",
        ))
    return problems


def _validate_membership(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if not context.member:
        problems.append(_problem(
            "project.membership_required", "project",
            "You no longer have access to this project.", "Choose an accessible project",
        ))


def _validate_project(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if not context.project_active:
        problems.append(_problem(
            "project.inactive", "project", "This project is not active for new productions.",
            "Reactivate the project",
        ))


def _validate_stream(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if not context.stream_key:
        problems.append(_problem(
            "destination.stream_required", "stream_key",
            "Choose a destination format before starting.", "Choose a destination",
        ))
        return
    stream = next((item for item in context.streams if item.get("key") == context.stream_key), None)
    if stream is None or stream.get("project_id") != context.project_id:
        problems.append(_problem(
            "destination.stream_unavailable", "stream_key",
            "Choose a destination format available to this project.", "Choose a destination",
        ))
    elif stream.get("enabled") is not True:
        problems.append(_problem(
            "destination.stream_disabled", "stream_key",
            "This destination format is turned off.", "Choose an enabled destination",
        ))


def _validate_connection(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    connection = context.connection
    if connection is None or connection.get("status") != "connected":
        problems.append(_problem(
            "destination.account_unavailable", "destination",
            "Connect the destination account before starting.", "Reconnect account",
        ))
        return
    if connection.get("verified_at") is None:
        problems.append(_problem(
            "destination.account_unverified", "destination",
            "Verify the destination account before starting.", "Reconnect account",
        ))
    expires_at = connection.get("expires_at")
    if _is_expired(expires_at):
        problems.append(_problem(
            "destination.account_expired", "destination",
            "The destination account connection has expired.", "Reconnect account",
        ))


def _validate_brief(
    context: DraftValidationContext, problems: list[BriefProblem]
) -> str | None:
    brief = context.brief or {}
    if not _meaningful(brief.get("core_idea")) and not _meaningful(
        brief.get("existing_script") or brief.get("script")
    ):
        problems.append(_problem(
            "brief.intent_required", "core_idea",
            "Add an idea or an existing script before starting.", "Describe the video",
        ))
    language = brief.get("language_pack")
    if not _meaningful(language):
        problems.append(_problem(
            "brief.language_required", "language_pack",
            "Choose Hindi or Hinglish before starting.", "Choose a language",
        ))
        return None
    if language not in _LANGUAGE_KEYS:
        problems.append(_problem(
            "brief.language_unsupported", "language_pack",
            "Choose a supported language pack for this production.", "Choose a language",
        ))
        return None
    presentation = brief.get("script_presentation")
    if presentation and presentation not in _SCRIPT_PRESENTATIONS[language]:
        problems.append(_problem(
            "captions.script_presentation_unsupported", "script_presentation",
            "Choose a script presentation supported by this language.",
            "Adjust script presentation",
        ))
    return str(language)


def _validate_profile(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    if context.profile_override:
        try:
            reject_internal_paths(dict(context.profile_override))
        except (ProfileError, TypeError, ValueError, AttributeError):
            problems.append(_problem(
                "production.override_invalid", "profile_override",
                "One of the production settings cannot be changed here.",
                "Adjust production settings",
            ))
    raw = _raw_config(context.effective_config)
    if raw is None:
        problems.append(_problem(
            "production.configuration_unavailable", "production",
            "The production settings are unavailable.", "Refresh production settings",
        ))
        return
    try:
        validate_effective(raw)
    except (ProfileError, TypeError, KeyError, AttributeError):
        problems.append(_problem(
            "production.configuration_invalid", "production",
            "The production settings need attention before starting.", "Review production settings",
        ))


def _validate_recipe(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    recipe = (context.brief or {}).get("recipe_key")
    if not _meaningful(recipe):
        problems.append(_problem(
            "production.recipe_required", "recipe_key",
            "Choose a production recipe before starting.", "Choose a recipe",
        ))
    elif recipe not in _RECIPE_KEYS:
        problems.append(_problem(
            "production.recipe_unsupported", "recipe_key",
            "Choose a production recipe that is available now.", "Choose a recipe",
        ))


def _validate_media(
    context: DraftValidationContext, language: str | None, problems: list[BriefProblem]
) -> None:
    if language is None:
        return
    raw = _raw_config(context.effective_config)
    voice = raw.get("voice") if isinstance(raw, Mapping) else None
    model_id = voice.get("model_id") if isinstance(voice, Mapping) else None
    if model_id not in _MULTILINGUAL_VOICE_MODELS:
        problems.append(_problem(
            "voice.language_unsupported", "language_pack",
            "The inherited narrator does not support this language.",
            "Choose a compatible narrator",
        ))


def _validate_references(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    needs_rights_review = any(
        reference.get("intended_use") == "rights_review_required"
        for reference in context.references
    )
    if needs_rights_review:
        problems.append(_problem(
            "references.rights_review_required", "references",
            "A reference needs a rights decision before production can start.",
            "Review source rights",
        ))


def _validate_approval(context: DraftValidationContext, problems: list[BriefProblem]) -> None:
    policy = context.approval_policy or {}
    preserved = context.approval_safeguards_preserved and policy.get(
        "safeguards_preserved", True
    ) is not False
    if not preserved:
        problems.append(_problem(
            "approval.safeguards_required", "approval_policy",
            "Approval settings must keep required safety checks.", "Review approvals",
        ))


def _validate_preview_and_cost(
    context: DraftValidationContext, problems: list[BriefProblem]
) -> None:
    preview = context.preview
    if preview is None:
        problems.append(_problem(
            "preview.required", "preview", "Create a current cost preview before starting.",
            "Refresh preview",
        ))
    elif preview.get("fresh") is not True:
        problems.append(_problem(
            "preview.stale", "preview", "Refresh the preview after recent changes.",
            "Refresh preview",
        ))
    if preview and preview.get("unpriced_stages"):
        problems.append(_problem(
            "cost.unpriced_stage", "preview", "All paid production stages need a price.",
            "Adjust cost",
        ))
    maximum = context.max_authorized_cost_cents
    if maximum is None:
        problems.append(_problem(
            "cost.authorization_required", "max_authorized_cost_cents",
            "Authorize a maximum cost before starting.", "Adjust cost",
        ))
    else:
        high = preview.get("high_cents") if preview else None
        if isinstance(high, int) and high > maximum:
            problems.append(_problem(
                "cost.authorization_exceeded", "max_authorized_cost_cents",
                "The preview is higher than the authorized maximum.", "Adjust cost",
            ))
        exceeds_project_limit = (
            context.project_cost_limit_cents is not None
            and isinstance(high, int)
            and high > context.project_cost_limit_cents
        )
        if exceeds_project_limit:
            problems.append(_problem(
                "cost.project_limit_exceeded", "max_authorized_cost_cents",
                "The preview is higher than this project's cost limit.", "Adjust cost",
            ))
    if not context.budget_allows_start:
        problems.append(_problem(
            "budget.start_unavailable", "budget",
            "This project cannot begin new paid work right now.",
            "Adjust cost",
        ))


def _raw_config(config: EffectiveConfig | Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if isinstance(config, EffectiveConfig):
        return config.raw
    return config


def _meaningful(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_expired(value: Any) -> bool:
    if not isinstance(value, dt.datetime):
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value <= dt.datetime.now(dt.timezone.utc)


def _problem(code: str, field: str, message: str, recovery: str) -> BriefProblem:
    return BriefProblem(code=code, field=field, message=message, recovery=recovery)
