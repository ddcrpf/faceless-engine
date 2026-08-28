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
            "project_id": "project-1",
            "platform": "youtube",
            "status": "connected",
            "verified_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(days=1),
        },
        brief={
            "core_idea": "नमक का इतिहास",
            "language_pack": "hindi",
            "recipe_key": "illustrated_documentary",
            "script_presentation": "devanagari",
        },
        effective_config=effective_config,
        preview={
            "fresh": True,
            "low_cents": 20,
            "likely_cents": 30,
            "high_cents": 40,
            "unpriced_stages": [],
        },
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

    body = supported_options(
        effective_config,
        [
            *streams,
            {"project_id": "project-2", "key": "instagram_reel", "enabled": True},
        ],
    )

    assert body["streams"] == [{"key": "youtube_short"}]


def test_options_omit_non_producible_and_unscoped_streams(effective_config, streams):
    from engine.briefs.options import supported_options

    body = supported_options(
        effective_config,
        [
            {"project_id": "project-1", "key": "youtube_longform", "enabled": True},
            {"key": "youtube_short", "enabled": True},
            *streams,
        ],
    )

    assert body["streams"] == [{"key": "youtube_short"}]


def test_options_never_expose_provider_or_renderer_internals(effective_config, streams):
    from engine.briefs.options import supported_options

    raw = json.dumps(supported_options(effective_config, streams))

    for internal in ("voice_id", "model_id", "elevenlabs", "ken_burns", "flux"):
        assert internal not in raw


def test_options_return_safe_effective_media_summaries(effective_config, streams):
    from engine.briefs.options import supported_options

    body = supported_options(effective_config, streams)

    assert body["narrator"] == {
        "source": "inherited",
        "language_packs": ["hindi", "hinglish"],
    }
    assert body["captions"] == {
        "source": "inherited",
        "script_presentations": ["devanagari", "mixed", "roman"],
    }
    assert body["music"] == {"enabled": True, "can_toggle": True}


def test_options_skip_malformed_streams_and_never_guess_music_state(effective_config):
    from engine.briefs.options import supported_options

    raw = copy.deepcopy(effective_config.raw)
    raw["render"]["music"]["enabled"] = "yes"
    malformed_config = replace(effective_config, raw=raw)

    body = supported_options(malformed_config, [None, "stream", {"key": "youtube_short"}])

    assert body["streams"] == []
    assert body["music"] == {"available": False}


def test_missing_language_never_falls_back_to_english(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(context.with_language(None))

    assert [(p.code, p.field) for p in problems] == [("brief.language_required", "language_pack")]


def test_validation_returns_all_independent_problems(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(context.with_missing_intent_and_unverified_account())

    assert {p.code for p in problems} == {"brief.intent_required", "destination.account_unverified"}


def test_non_producible_stream_and_wrong_connection_platform_block_start(context, streams):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            stream_key="youtube_longform",
            streams=[{**streams[1], "enabled": True}],
            connection={**context.connection, "platform": "instagram"},
        )
    )

    assert {(problem.code, problem.field) for problem in problems} == {
        ("destination.stream_unsupported", "stream_key"),
        ("destination.account_platform_mismatch", "destination"),
    }


@pytest.mark.parametrize(
    ("expires_at", "code"),
    [
        ("not-a-timestamp", "destination.account_expiry_invalid"),
        ("2000-01-01T00:00:00+00:00", "destination.account_expired"),
    ],
)
def test_invalid_or_expired_serialized_connection_expiry_blocks_start(context, expires_at, code):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            connection={**context.connection, "expires_at": expires_at},
        )
    )

    assert [(problem.code, problem.field) for problem in problems] == [(code, "destination")]


@pytest.mark.parametrize(
    ("connection", "code"),
    [
        ({"project_id": "project-2"}, "destination.account_project_mismatch"),
        ({"verified_at": ""}, "destination.account_unverified"),
        ({"verified_at": "not-a-timestamp"}, "destination.account_verification_invalid"),
    ],
)
def test_connection_requires_project_binding_and_valid_verification(context, connection, code):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(replace(context, connection={**context.connection, **connection}))

    assert code in {problem.code for problem in problems}


def test_explicit_trusted_connection_match_can_prove_project_scope(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            connection={
                key: value for key, value in context.connection.items() if key != "project_id"
            },
            connection_project_matches=True,
        )
    )

    assert problems == []


def test_connection_project_identity_cannot_conflict_with_trusted_match(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            connection={**context.connection, "project_id": "project-2"},
            connection_project_matches=True,
        )
    )

    assert [(problem.code, problem.field) for problem in problems] == [
        ("destination.account_project_mismatch", "destination")
    ]


def test_missing_preview_does_not_hide_missing_cost_authorization(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            preview=None,
            max_authorized_cost_cents=None,
        )
    )

    assert {problem.code for problem in problems} == {
        "preview.required",
        "cost.authorization_required",
    }


def test_malformed_cost_inputs_return_safe_problems_without_type_errors(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            preview={"fresh": True, "low_cents": 0, "likely_cents": 1, "high_cents": True},
            max_authorized_cost_cents=True,
            item_cost_limit_cents=-1,
            project_cost_limit_cents="50",
            budget_remaining_cents=False,
        )
    )

    assert {problem.code for problem in problems} == {
        "preview.invalid",
        "cost.authorization_invalid",
        "cost.item_limit_invalid",
        "cost.project_limit_invalid",
        "budget.limit_invalid",
    }


def test_non_boolean_preview_freshness_is_invalid(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            preview={
                "fresh": 1,
                "low_cents": 0,
                "likely_cents": 1,
                "high_cents": 2,
                "unpriced_stages": [],
            },
        )
    )

    assert [(problem.code, problem.field) for problem in problems] == [
        ("preview.invalid", "preview")
    ]


def test_stale_preview_does_not_hide_unpriced_work(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            preview={
                "fresh": False,
                "low_cents": 0,
                "likely_cents": 1,
                "high_cents": 2,
                "unpriced_stages": ["voice"],
            },
        )
    )

    assert {problem.code for problem in problems} == {"preview.stale", "cost.unpriced_stage"}


def test_cost_limits_are_evaluated_independently(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            preview={
                "fresh": True,
                "low_cents": 10,
                "likely_cents": 20,
                "high_cents": 50,
                "unpriced_stages": [],
            },
            max_authorized_cost_cents=40,
            item_cost_limit_cents=30,
            project_cost_limit_cents=20,
            budget_remaining_cents=10,
            budget_allows_start=False,
        )
    )

    assert {problem.code for problem in problems} == {
        "cost.authorization_exceeded",
        "cost.item_limit_exceeded",
        "cost.project_limit_exceeded",
        "budget.limit_exceeded",
        "budget.start_unavailable",
    }


def test_rights_review_reference_blocks_start(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            references=({"intended_use": "rights_review_required"},),
        )
    )

    assert {p.code for p in problems} == {
        "references.rights_review_required",
        "references.declaration_invalid",
        "references.provenance_required",
    }


def test_unknown_rights_intent_keeps_independent_declaration_problems(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            references=(
                {
                    "intended_use": "unknown",
                    "attribution_required": "yes",
                    "may_publish": "yes",
                },
            ),
        )
    )

    assert {p.code for p in problems} == {
        "references.intent_unsupported",
        "references.declaration_invalid",
        "references.provenance_required",
    }


def test_unknown_rights_intent_keeps_required_attribution_problem(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            references=(
                {
                    "source_kind": "description",
                    "source_value": "source",
                    "intended_use": "unknown",
                    "attribution_required": True,
                },
            ),
        )
    )

    assert {p.code for p in problems} == {
        "references.intent_unsupported",
        "references.attribution_required",
    }


@pytest.mark.parametrize(
    "reference",
    [
        {
            "source_kind": "description",
            "source_value": "Pacing reference",
            "intended_use": "inspiration_only",
            "rights_status": "creator_declared",
        },
        {
            "source_kind": "upload",
            "storage_uri": "drafts/owned.mp4",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        {
            "source_kind": "url",
            "source_value": "https://archive.example/license",
            "intended_use": "licensed",
            "rights_status": "licensed",
        },
        {
            "source_kind": "url",
            "source_value": "https://archive.example/public-domain",
            "intended_use": "public_domain",
            "rights_status": "public_domain",
        },
    ],
)
def test_supported_rights_intents_with_required_declarations_can_start(context, reference):
    from engine.briefs.validation import validate_draft

    assert validate_draft(replace(context, references=(reference,))) == []


def test_incomplete_or_unknown_rights_declarations_block_start(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            references=(
                {"source_kind": "url", "intended_use": "licensed", "rights_status": "licensed"},
                {"source_kind": "description", "source_value": "source", "intended_use": "unknown"},
                {
                    "source_kind": "description",
                    "source_value": "source",
                    "intended_use": "public_domain",
                    "rights_status": "public_domain",
                    "attribution_required": True,
                },
                {
                    "source_kind": "unknown",
                    "source_value": "source",
                    "intended_use": "creator_owned",
                    "rights_status": "licensed",
                },
                {
                    "source_kind": "description",
                    "source_value": "pacing only",
                    "intended_use": "inspiration_only",
                    "rights_status": "creator_declared",
                    "may_publish": True,
                },
            ),
        )
    )

    assert {problem.code for problem in problems} == {
        "references.provenance_required",
        "references.intent_unsupported",
        "references.attribution_required",
        "references.declaration_invalid",
        "references.rights_status_invalid",
        "references.publish_not_allowed",
    }


def test_non_boolean_attribution_requirement_is_not_accepted(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            references=(
                {
                    "source_kind": "description",
                    "source_value": "owned material",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                    "attribution_required": 1,
                },
            ),
        )
    )

    assert [(problem.code, problem.field) for problem in problems] == [
        ("references.declaration_invalid", "references")
    ]


def test_multiple_malformed_reference_booleans_report_one_declaration_problem(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            references=(
                {
                    "source_kind": "description",
                    "source_value": "owned material",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                    "attribution_required": "yes",
                    "may_publish": "yes",
                },
            ),
        )
    )

    assert [(problem.code, problem.field) for problem in problems] == [
        ("references.declaration_invalid", "references")
    ]


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("streams", None, "destination.streams_invalid"),
        ("brief", ["not-a-brief"], "brief.invalid"),
        ("references", None, "references.invalid"),
        ("references", "not-a-list", "references.invalid"),
        ("references", ("not-a-reference",), "references.declaration_invalid"),
        ("approval_policy", ["not-a-policy"], "approval.policy_invalid"),
    ],
)
def test_malformed_dynamic_validation_inputs_return_safe_problems(context, field, value, code):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(replace(context, **{field: value}))

    assert code in {problem.code for problem in problems}


def test_non_boolean_approval_safeguards_are_not_accepted(context):
    from engine.briefs.validation import validate_draft

    problems = validate_draft(
        replace(
            context,
            approval_safeguards_preserved=1,
            approval_policy={"safeguards_preserved": 1},
        )
    )

    assert {problem.code for problem in problems} == {"approval.safeguards_invalid"}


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


def test_inherits_supported_production_defaults_but_explicit_none_is_not_filled(context):
    from engine.briefs.validation import validate_draft

    inherited = replace(context, brief={"core_idea": "नमक का इतिहास"})

    assert validate_draft(inherited) == []
    assert [
        (problem.code, problem.field) for problem in validate_draft(inherited.with_language(None))
    ] == [("brief.language_required", "language_pack")]


def test_profile_override_wins_over_production_defaults_and_validates_every_field(context):
    from engine.briefs.validation import validate_draft

    inherited = replace(context, brief={"core_idea": "नमक का इतिहास"})
    override = replace(
        inherited,
        profile_override={
            "production": {
                "language_pack": "hinglish",
                "register": "friendly",
                "script_presentation": "roman",
                "recipe_key": "illustrated_documentary",
                "target_duration_s": 30,
                "hook_enabled": False,
            }
        },
    )
    invalid = replace(
        inherited,
        profile_override={
            "production": {
                "register": "",
                "script_presentation": "roman",
                "target_duration_s": 0,
                "hook_enabled": 1,
            }
        },
    )

    assert validate_draft(override) == []
    assert {problem.code for problem in validate_draft(invalid)} == {
        "production.register_required",
        "captions.script_presentation_unsupported",
        "production.duration_invalid",
        "production.hook_invalid",
    }


def test_invalid_effective_captions_and_music_block_start(context, effective_config):
    from engine.briefs.validation import validate_draft

    raw = copy.deepcopy(effective_config.raw)
    raw["render"]["captions"]["size_px"] = 0
    raw["render"]["music"]["enabled"] = "yes"
    invalid_media = replace(effective_config, raw=raw)

    assert {
        problem.code for problem in validate_draft(replace(context, effective_config=invalid_media))
    } == {"captions.configuration_invalid", "music.configuration_invalid"}


def test_invalid_media_does_not_hide_independent_profile_failure(context, effective_config):
    from engine.briefs.validation import validate_draft

    raw = copy.deepcopy(effective_config.raw)
    raw["render"]["music"]["enabled"] = "yes"
    raw["factcheck_tools"] = []
    invalid_config = replace(effective_config, raw=raw)
    problems = validate_draft(replace(context, effective_config=invalid_config))

    assert {problem.code for problem in problems} == {
        "music.configuration_invalid",
        "production.configuration_invalid",
    }


def test_invalid_media_does_not_hide_later_profile_failure(context, effective_config):
    from engine.briefs.validation import validate_draft

    raw = copy.deepcopy(effective_config.raw)
    raw["render"]["music"]["enabled"] = "yes"
    raw["production"]["register"] = ""
    invalid_config = replace(effective_config, raw=raw)
    problems = validate_draft(replace(context, effective_config=invalid_config))

    assert {problem.code for problem in problems} == {
        "music.configuration_invalid",
        "production.configuration_invalid",
        "production.register_required",
    }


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
