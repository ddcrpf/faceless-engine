from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


@pytest.fixture()
def effective_config():
    from engine.profiles.config import EffectiveConfig, canonical_hash

    fixture = Path(__file__).parent / "fixtures" / "history_animation_golden.json"
    raw = json.loads(fixture.read_text(encoding="utf-8"))
    raw["production"] = {
        "language_pack": "hindi",
        "register": "conversational",
        "script_presentation": "devanagari",
        "recipe_key": "illustrated_documentary",
        "target_duration_s": 45,
        "hook_enabled": True,
    }
    return EffectiveConfig("project-1", raw, canonical_hash(raw), {})


@pytest.fixture()
def streams():
    return [
        {"project_id": "project-1", "key": "youtube_short", "enabled": True},
        {"project_id": "project-1", "key": "youtube_longform", "enabled": False},
    ]


@pytest.fixture()
def context(effective_config, streams):
    from engine.briefs.validation import DraftValidationContext

    return DraftValidationContext(
        member=True,
        project_active=True,
        project_id="project-1",
        stream_key="youtube_short",
        streams=streams,
        connection={
            "status": "connected",
            "verified_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(days=1),
        },
        brief={"core_idea": "नमक का इतिहास", "language_pack": "hindi",
               "recipe_key": "illustrated_documentary",
               "script_presentation": "devanagari"},
        effective_config=effective_config,
        preview={"fresh": True, "high_cents": 40, "unpriced_stages": []},
        max_authorized_cost_cents=50,
        budget_allows_start=True,
    )


def test_only_implemented_recipe_is_offered(effective_config, streams):
    from engine.briefs.options import supported_options

    body = supported_options(effective_config, streams)

    assert [item["key"] for item in body["recipes"]] == ["illustrated_documentary"]
    assert [item["key"] for item in body["language_packs"]] == ["hindi", "hinglish"]
    assert body["streams"] == [{"key": "youtube_short"}]


def test_options_omit_enabled_streams_from_another_project(effective_config, streams):
    from engine.briefs.options import supported_options

    body = supported_options(effective_config, [
        *streams,
        {"project_id": "project-2", "key": "instagram_reel", "enabled": True},
    ])

    assert body["streams"] == [{"key": "youtube_short"}]


def test_options_never_expose_provider_or_renderer_internals(effective_config, streams):
    from engine.briefs.options import supported_options

    raw = json.dumps(supported_options(effective_config, streams))

    for internal in ("voice_id", "model_id", "elevenlabs", "ken_burns", "flux"):
        assert internal not in raw


def test_missing_language_never_falls_back_to_english(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(context.with_language(None))

    assert [(p.code, p.field) for p in problems] == [
        ("brief.language_required", "language_pack")
    ]


def test_validation_returns_all_independent_problems(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(context.with_missing_intent_and_unverified_account())

    assert {p.code for p in problems} == {
        "brief.intent_required", "destination.account_unverified"
    }


def test_missing_preview_does_not_hide_missing_cost_authorization(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(replace(
        context,
        preview=None,
        max_authorized_cost_cents=None,
    ))

    assert {problem.code for problem in problems} == {
        "preview.required", "cost.authorization_required"
    }


def test_rights_review_reference_blocks_start(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(replace(
        context,
        references=({"intended_use": "rights_review_required"},),
    ))

    assert [(p.code, p.field, p.recovery) for p in problems] == [
        ("references.rights_review_required", "references", "Review source rights")
    ]


def test_unsupported_voice_returns_safe_language_problem(context, effective_config):
    from engine.briefs.validation import validate_draft

    raw = copy.deepcopy(effective_config.raw)
    raw["voice"]["model_id"] = "unknown-model"
    unsafe_voice = replace(effective_config, raw=raw)

    problems = validate_draft(replace(context, effective_config=unsafe_voice))

    assert [(p.code, p.field, p.recovery) for p in problems] == [
        ("voice.language_unsupported", "language_pack", "Choose a compatible narrator")
    ]
    assert "unknown-model" not in problems[0].message


def test_projection_allows_only_supported_production_overrides():
    from engine.profiles.config import ProfileError
    from engine.profiles.projection import project_settings, reject_internal_paths

    raw = {
        "production": {
            "language_pack": "hindi",
            "register": "conversational",
            "script_presentation": "devanagari",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 45,
            "hook_enabled": True,
            "provider_model": "do-not-expose",
        },
        "voice": {"voice_id": "do-not-expose", "model_id": "do-not-expose"},
        "render": {"renderer": "do-not-expose"},
        "prompts": {"script": "do-not-expose"},
    }

    assert project_settings(raw) == {
        "production": {
            "language_pack": "hindi",
            "register": "conversational",
            "script_presentation": "devanagari",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 45,
            "hook_enabled": True,
        }
    }
    with pytest.raises(ProfileError, match="Production"):
        reject_internal_paths({"production": {"provider_model": "no"}})
