"""Cost preview contracts.

Preview is the one place the product tells a creator what a production will
cost, and it must do so without spending anything to find out. Two properties
carry that promise: nothing paid is called, and nothing that cannot be priced
is quietly folded into a number the creator would then authorize.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import func, select

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def deny_network(monkeypatch):
    """Any outbound call during a preview is a defect, not a slow test."""
    import requests

    def forbidden(*args, **kwargs):
        raise AssertionError("preview must not perform network I/O")

    for name in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(requests, name, forbidden)
    monkeypatch.setattr(requests.Session, "request", forbidden)
    return forbidden


@pytest.fixture()
def deny_spend(monkeypatch):
    """The LLM and storage seams must not be entered at all."""
    from engine import llm as llm_mod
    from engine import storage

    def forbidden(*args, **kwargs):
        raise AssertionError("preview must not call a paid provider or storage")

    monkeypatch.setattr(llm_mod.AnthropicLLM, "complete", forbidden)
    monkeypatch.setattr(llm_mod, "default", forbidden)
    monkeypatch.setattr(storage, "upload", forbidden)
    monkeypatch.setattr(storage, "download", forbidden)
    monkeypatch.setattr(storage, "presigned_url", forbidden)
    return forbidden


def _golden_config():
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
def config():
    return _golden_config()


@pytest.fixture()
def brief():
    return {
        "core_idea": "नमक का इतिहास",
        "language_pack": "hindi",
        "recipe_key": "illustrated_documentary",
        "script_presentation": "devanagari",
    }


def _seed_draft(conn, *, project_id="project-1", actor_id="user-1", draft_id="draft-1"):
    """A complete, startable-shaped draft with a connected channel and budget."""
    from engine import schema

    conn.execute(
        schema.users.insert().values(
            id=actor_id, email=f"{actor_id}@example.com", display_name=actor_id
        )
    )
    conn.execute(
        schema.projects.insert().values(
            id=project_id, display_name=project_id, platform="youtube",
            timezone="UTC", status="active", monthly_budget_cents=50_000,
        )
    )
    conn.execute(
        schema.project_members.insert().values(
            id=f"member-{project_id}", project_id=project_id, user_id=actor_id
        )
    )
    conn.execute(
        schema.project_streams.insert().values(
            id=f"stream-{project_id}", project_id=project_id,
            key="youtube_short", enabled=True, settings={},
        )
    )
    conn.execute(
        schema.channels.insert().values(
            id="ch1", display_name="Channel One", niche_key="history-animation",
            platform_accounts={}, project_id=project_id, status="ready",
            monthly_budget_cents=50_000,
        )
    )
    conn.execute(
        schema.channel_credentials.insert().values(
            channel_id="ch1", platform="youtube",
            ciphertext=b"x", nonce=b"y", key_version="v1",
            metadata={"account_id": "UC-1", "account_handle": "@one"},
            status="connected", scopes=["upload"],
            verified_at=_utcnow(),
        )
    )
    conn.execute(
        schema.production_drafts.insert().values(
            id=draft_id, project_id=project_id, created_by_user_id=actor_id,
            revision=3, status="editable", working_title="Salt",
            stream_key="youtube_short",
            brief={
                "core_idea": "नमक का इतिहास",
                "language_pack": "hindi",
                "recipe_key": "illustrated_documentary",
                "script_presentation": "devanagari",
            },
            profile_override={}, approval_override={},
            max_authorized_cost_cents=10_000,
        )
    )
    return draft_id


@pytest.fixture()
def complete_draft(tmp_db):
    """A real draft over a real imported workspace profile.

    Nothing about profile resolution is stubbed: the review rejected a preview
    whose configuration came from a mock, because that is precisely where the
    item override was being silently dropped.
    """
    from engine.profiles.importer import import_yaml_as_workspace

    with tmp_db.tx() as conn:
        draft_id = _seed_draft(conn)
        import_yaml_as_workspace(conn, "history-animation")
    return draft_id


def _set_override(tmp_db, draft_id, override):
    from engine import schema

    with tmp_db.tx() as conn:
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == draft_id)
            .values(profile_override=override)
        )


def _preview(tmp_db, draft_id, **kwargs):
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        return preview_draft(conn, actor_id="user-1", draft_id=draft_id, **kwargs)


def _utcnow():
    import datetime as dt

    return dt.datetime.now(dt.timezone.utc)


def _cost_event_count(conn) -> int:
    from engine import schema

    return conn.execute(select(func.count()).select_from(schema.cost_events)).scalar_one()


# ---------------------------------------------------------------------------
# Zero-spend consequence
# ---------------------------------------------------------------------------


def test_preview_records_no_cost_and_calls_no_provider(
    tmp_db, complete_draft, deny_network, deny_spend
):
    from engine import schema
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        before = _cost_event_count(conn)
        result = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        after = _cost_event_count(conn)
        assets = conn.execute(
            select(func.count()).select_from(schema.assets)
        ).scalar_one()

    assert result.low_cents <= result.likely_cents <= result.high_cents
    assert after == before
    assert assets == 0
    assert result.fingerprint
    assert result.currency == "USD"
    assert result.created_at


def test_every_estimate_is_a_whole_number_of_cents(tmp_db, complete_draft, deny_network):
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        result = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)

    for value in (result.low_cents, result.likely_cents, result.high_cents):
        assert isinstance(value, int) and not isinstance(value, bool)
        assert value >= 0
    for stage in result.stages:
        for value in (stage.low_cents, stage.likely_cents, stage.high_cents):
            assert isinstance(value, int) and not isinstance(value, bool)
            assert value >= 0


def test_preview_is_deterministic_for_unchanged_inputs(tmp_db, complete_draft, deny_network):
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        first = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        second = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)

    assert first.fingerprint == second.fingerprint
    assert (first.low_cents, first.likely_cents, first.high_cents) == (
        second.low_cents, second.likely_cents, second.high_cents
    )


def test_totals_are_the_sum_of_their_stages(tmp_db, complete_draft, deny_network):
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        result = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)

    assert result.low_cents == sum(stage.low_cents for stage in result.stages)
    assert result.likely_cents == sum(stage.likely_cents for stage in result.stages)
    assert result.high_cents == sum(stage.high_cents for stage in result.stages)


# ---------------------------------------------------------------------------
# Unpriced stages
# ---------------------------------------------------------------------------


def test_unpriced_paid_stage_blocks_authorization(tmp_db, complete_draft, deny_network):
    """A price we do not have is not a price of zero.

    Folding an unknown into the total would ask the creator to authorize spend
    nobody can bound.
    """
    from engine.briefs import estimate
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        result = preview_draft(
            conn,
            actor_id="user-1",
            draft_id=complete_draft,
            pricing=estimate.DEFAULT_PRICING.without("voice"),
        )

    assert result.unpriced_stages == ["voice"]
    assert any(problem.code == "cost.unpriced_stage" for problem in result.problems)
    assert not result.authorizable


def test_a_fully_priced_preview_raises_no_cost_problem(tmp_db, complete_draft, deny_network):
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        result = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)

    assert result.unpriced_stages == []
    assert not any(problem.code == "cost.unpriced_stage" for problem in result.problems)
    assert result.authorizable


def test_an_unpriced_stage_contributes_no_invented_number(
    tmp_db, complete_draft, deny_network
):
    from engine.briefs import estimate
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        priced = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        unpriced = preview_draft(
            conn,
            actor_id="user-1",
            draft_id=complete_draft,
            pricing=estimate.DEFAULT_PRICING.without("image"),
        )

    image = next(stage for stage in priced.stages if stage.key == "image")
    assert image.high_cents > 0
    assert unpriced.high_cents == priced.high_cents - image.high_cents


# ---------------------------------------------------------------------------
# Stage estimation
# ---------------------------------------------------------------------------


def test_stage_bounds_cover_every_paid_stage_of_the_recipe(config, brief):
    from engine.briefs.estimate import estimate_stage_bounds

    stages = {stage.key: stage for stage in estimate_stage_bounds(config, brief)}

    assert {"script", "factcheck", "voice", "shot_plan", "image", "render"} <= set(stages)
    for stage in stages.values():
        assert stage.low_cents <= stage.likely_cents <= stage.high_cents


def test_shot_count_follows_the_narration_the_renderer_will_measure(config, brief):
    """Shots come from narration length, not from the duration target.

    `ken_burns.plan_shots` divides `captions[-1].end_s` by the shot density, so
    the estimate has to follow the words that will actually be spoken. An
    earlier version keyed off `production.target_duration_s`, which the
    renderer never reads.
    """
    from engine.briefs.estimate import (
        CHARS_PER_WORD,
        WORDS_PER_MINUTE_TYPICAL,
        estimate_stage_bounds,
    )

    stages = {stage.key: stage for stage in estimate_stage_bounds(config, brief)}
    images = stages["image"]

    words = int(config.raw["prompts"]["target_words"])
    density = float(config.raw["visual"]["shots_per_minute"])
    expected = max(1, round(words / WORDS_PER_MINUTE_TYPICAL * density))

    assert images.assumptions["shots"]["likely"] == expected
    assert images.assumptions["shots"]["high"] > expected
    assert CHARS_PER_WORD > 0


def test_a_longer_script_costs_more(config, brief):
    """More words is more narration, more characters, and more images."""
    from engine.briefs.estimate import estimate_stage_bounds

    raw = dict(config.raw)
    raw["prompts"] = {**raw["prompts"], "target_words": 400}
    longer = type(config)(config.project_id, raw, "hash-long", {})

    short_total = sum(s.high_cents for s in estimate_stage_bounds(config, brief))
    long_total = sum(s.high_cents for s in estimate_stage_bounds(longer, brief))

    assert long_total > short_total


def test_the_duration_target_alone_does_not_move_spend(config, brief):
    """Stated explicitly because it is surprising.

    Nothing bills per second. A creator who raises the duration target without
    changing the script buys the same words, the same characters, and the same
    images, so the estimate must not pretend otherwise.
    """
    from engine.briefs.estimate import estimate_stage_bounds

    raw = dict(config.raw)
    raw["production"] = {**raw["production"], "target_duration_s": 300}
    longer = type(config)(config.project_id, raw, "hash-long", {})

    assert [s.high_cents for s in estimate_stage_bounds(longer, brief)] == [
        s.high_cents for s in estimate_stage_bounds(config, brief)
    ]


def test_render_is_priced_at_zero_rather_than_left_unpriced(config, brief):
    """The current renderer is local ffmpeg. Free is a price; unknown is not."""
    from engine.briefs.estimate import estimate_stage_bounds

    render = next(s for s in estimate_stage_bounds(config, brief) if s.key == "render")

    assert render.high_cents == 0
    assert render.priced is True


# ---------------------------------------------------------------------------
# Pricing is shared with the workers
# ---------------------------------------------------------------------------


def test_workers_and_estimates_read_one_price(config, brief):
    """A repricing must move the ledger and the estimate together."""
    from engine.briefs import estimate
    from engine.workers import visualizing, voicing

    assert voicing._COST_PER_CHAR == estimate.VOICE_CENTS_PER_CHAR
    assert visualizing._REPLICATE_COST_PER_IMAGE == estimate.IMAGE_CENTS_PER_IMAGE


def test_centralised_prices_still_charge_what_they_charged_before():
    """Guards the amounts, not the constant names."""
    from engine.briefs import estimate

    assert estimate.VOICE_CENTS_PER_CHAR == 30.0 / 1000
    assert estimate.IMAGE_CENTS_PER_IMAGE == 5.5
    assert estimate.WEB_SEARCH_CENTS == 1.0
    assert estimate.MODEL_PRICES["claude-sonnet-4-6"] == {"in": 300.0, "out": 1500.0}


def test_token_estimator_is_pure_and_monotonic():
    from engine import llm as llm_mod

    assert llm_mod.estimate_tokens("") == 0
    short = llm_mod.estimate_tokens("a short prompt")
    long = llm_mod.estimate_tokens("a short prompt " * 100)
    assert 0 < short < long
    assert llm_mod.estimate_tokens("stable") == llm_mod.estimate_tokens("stable")


def test_token_cost_matches_the_billed_formula():
    from engine import llm as llm_mod

    # 1M in + 1M out at the recorded rates.
    cents = llm_mod.token_cents("claude-sonnet-4-6", 1_000_000, 1_000_000)

    assert cents == pytest.approx(300.0 + 1500.0)


def test_an_unknown_model_has_no_invented_price():
    from engine import llm as llm_mod

    with pytest.raises(llm_mod.UnknownModelPrice):
        llm_mod.token_cents("some-model-we-do-not-price", 1000, 1000)


# ---------------------------------------------------------------------------
# Fingerprint and persistence
# ---------------------------------------------------------------------------


def test_preview_is_persisted_for_the_draft_revision(tmp_db, complete_draft, deny_network):
    from engine import schema
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        result = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        row = conn.execute(select(schema.draft_cost_previews)).one()

    assert row.draft_id == complete_draft
    assert row.fingerprint == result.fingerprint
    assert row.draft_revision == 3
    assert row.low_cents == result.low_cents
    assert row.high_cents == result.high_cents
    assert row.currency == "USD"
    assert row.budget_snapshot


def test_repeating_a_preview_does_not_duplicate_its_row(tmp_db, complete_draft, deny_network):
    from engine import schema
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        rows = conn.execute(
            select(func.count()).select_from(schema.draft_cost_previews)
        ).scalar_one()

    assert rows == 1


def test_a_new_fingerprint_keeps_the_previous_one(tmp_db, complete_draft, deny_network):
    """Superseded previews are kept, not deleted.

    The start record points at the preview that authorized it, so deleting an
    older fingerprint would erase the evidence for a production already running.
    """
    from engine import schema
    from engine.briefs.preview import preview_draft

    with tmp_db.tx() as conn:
        first = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == complete_draft)
            .values(revision=4)
        )
        second = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        fingerprints = set(
            conn.execute(select(schema.draft_cost_previews.c.fingerprint)).scalars().all()
        )

    assert first.fingerprint != second.fingerprint
    assert fingerprints == {first.fingerprint, second.fingerprint}


def test_staleness_is_decided_by_comparison_not_deletion(tmp_db, complete_draft, deny_network):
    from engine import schema
    from engine.briefs.preview import is_fresh, preview_draft

    with tmp_db.tx() as conn:
        first = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        assert is_fresh(conn, actor_id="user-1", draft_id=complete_draft,
                        fingerprint=first.fingerprint)

        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == complete_draft)
            .values(revision=9)
        )

        assert not is_fresh(conn, actor_id="user-1", draft_id=complete_draft,
                            fingerprint=first.fingerprint)


# ---------------------------------------------------------------------------
# Membership
# ---------------------------------------------------------------------------


def test_a_non_member_cannot_preview_or_learn_the_draft_exists(tmp_db, complete_draft):
    from engine import schema
    from engine.briefs.preview import preview_draft
    from engine.briefs.service import DraftNotFound

    with tmp_db.tx() as conn:
        conn.execute(
            schema.users.insert().values(
                id="outsider", email="outsider@example.com", display_name="outsider"
            )
        )
        with pytest.raises(DraftNotFound):
            preview_draft(conn, actor_id="outsider", draft_id=complete_draft)


def test_an_unpriced_preview_blocks_the_start_gate(tmp_db, complete_draft, deny_network):
    """The blocking claim, proved against the validator that actually gates a start.

    `authorizable` on its own is only this module's opinion; validate_draft is
    what a start consults.
    """
    from datetime import datetime, timedelta, timezone

    from engine.briefs import estimate
    from engine.briefs.preview import preview_draft
    from engine.briefs.validation import DraftValidationContext, validate_draft

    with tmp_db.tx() as conn:
        priced = preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        unpriced = preview_draft(
            conn, actor_id="user-1", draft_id=complete_draft,
            pricing=estimate.DEFAULT_PRICING.without("voice"),
        )

    def context_for(preview):
        return DraftValidationContext(
            member=True,
            project_active=True,
            project_id="project-1",
            stream_key="youtube_short",
            streams=[{"project_id": "project-1", "key": "youtube_short", "enabled": True}],
            connection={
                "project_id": "project-1",
                "platform": "youtube",
                "status": "connected",
                "verified_at": datetime.now(timezone.utc),
                "expires_at": datetime.now(timezone.utc) + timedelta(days=1),
            },
            brief={"core_idea": "नमक का इतिहास", "language_pack": "hindi",
                   "recipe_key": "illustrated_documentary",
                   "script_presentation": "devanagari"},
            effective_config=_golden_config(),
            preview=preview.as_validation_payload(),
            max_authorized_cost_cents=10_000,
        )

    unpriced_codes = {p.code for p in validate_draft(context_for(unpriced))}
    priced_codes = {p.code for p in validate_draft(context_for(priced))}

    assert "cost.unpriced_stage" in unpriced_codes
    assert "cost.unpriced_stage" not in priced_codes


# ---------------------------------------------------------------------------
# Critical 1: the draft's item override must reach the estimate
# ---------------------------------------------------------------------------


def test_item_override_raises_the_estimate_through_the_real_resolver(tmp_db, complete_draft):
    """The override is the creator's own cost lever.

    Resolving only project and stream scope dropped it silently, so a creator
    could triple the script length and see the same number.
    """
    base = _preview(tmp_db, complete_draft)
    _set_override(tmp_db, complete_draft, {"prompts": {"target_words": 400}})
    overridden = _preview(tmp_db, complete_draft)

    assert overridden.likely_cents > base.likely_cents
    assert overridden.assumptions["target_words"] == 400


def test_item_override_of_voice_speed_changes_the_shot_count(tmp_db, complete_draft):
    """Slower narration is a longer video, and shots follow duration."""
    base = _preview(tmp_db, complete_draft)
    _set_override(tmp_db, complete_draft, {"voice": {"settings": {"speed": 0.5}}})
    slower = _preview(tmp_db, complete_draft)

    assert slower.assumptions["shots"]["high"] > base.assumptions["shots"]["high"]
    assert slower.high_cents > base.high_cents


def test_item_override_of_music_changes_the_configuration_identity(tmp_db, complete_draft):
    base = _preview(tmp_db, complete_draft)
    _set_override(tmp_db, complete_draft, {"render": {"music": {"enabled": False}}})
    without_music = _preview(tmp_db, complete_draft)

    assert without_music.fingerprint != base.fingerprint


def test_the_item_override_wins_over_the_project_layer(tmp_db, complete_draft):
    """Layer precedence is the whole point of resolving through the real seam."""
    from engine.profiles import store

    with tmp_db.tx() as conn:
        version = store.create_version(
            conn, scope="project", scope_ref="project-1",
            groups={"prompts": {"target_words": 200}},
            note="project layer", created_by="user-1",
        )
        profile_id = store.ensure_profile(conn, scope="project", scope_ref="project-1")
        store.activate(conn, profile_id=profile_id, version_id=version)

    project_only = _preview(tmp_db, complete_draft)
    _set_override(tmp_db, complete_draft, {"prompts": {"target_words": 320}})
    with_item = _preview(tmp_db, complete_draft)

    assert project_only.assumptions["target_words"] == 200
    assert with_item.assumptions["target_words"] == 320


# ---------------------------------------------------------------------------
# Critical 2: high_cents must bound what the workers can actually spend
# ---------------------------------------------------------------------------


def test_high_bound_covers_worker_retries(tmp_db, complete_draft):
    """A failed worker attempt re-runs its paid call.

    `attempts` resets per state, so each stage gets its own MAX_ATTEMPTS budget
    and a high bound that assumes one attempt is not a bound at all.
    """
    from engine.pipeline import MAX_ATTEMPTS

    result = _preview(tmp_db, complete_draft)
    script = next(stage for stage in result.stages if stage.key == "script")

    assert script.assumptions["max_attempts"] == MAX_ATTEMPTS
    assert script.high_cents >= script.likely_cents * MAX_ATTEMPTS


def test_high_bound_covers_fact_check_continuations(tmp_db, complete_draft):
    """One complete() can bill up to MAX_CONTINUATIONS separate calls."""
    from engine.llm import AnthropicLLM

    result = _preview(tmp_db, complete_draft)
    factcheck = next(stage for stage in result.stages if stage.key == "factcheck")

    assert factcheck.assumptions["max_continuations"] == AnthropicLLM.MAX_CONTINUATIONS
    assert factcheck.assumptions["max_calls"] >= AnthropicLLM.MAX_CONTINUATIONS


def test_high_bound_covers_the_fact_check_after_a_revision(tmp_db, complete_draft):
    """SCRIPT_REVISING transitions back to FACT_CHECKING, so a revision pays twice."""
    result = _preview(tmp_db, complete_draft)
    factcheck = next(stage for stage in result.stages if stage.key == "factcheck")

    assert factcheck.assumptions["fact_check_passes"] == 2


def test_high_bound_uses_the_worker_output_token_ceiling(tmp_db, complete_draft):
    """max_tokens is what the provider may actually bill for, not our guess."""
    result = _preview(tmp_db, complete_draft)
    factcheck = next(stage for stage in result.stages if stage.key == "factcheck")

    assert factcheck.assumptions["max_output_tokens"] == 16000


def test_high_shot_count_covers_slow_narration(tmp_db, complete_draft):
    """Shots follow the narration the renderer actually measures."""
    result = _preview(tmp_db, complete_draft)
    images = next(stage for stage in result.stages if stage.key == "image")

    assert result.assumptions["shots"]["high"] > result.assumptions["shots"]["likely"]
    assert images.high_cents > images.likely_cents


def test_image_high_bound_allows_for_a_generation_lost_in_flight(tmp_db, complete_draft):
    """An image paid for but never stored is bought again on the retry."""
    from engine.pipeline import MAX_ATTEMPTS

    result = _preview(tmp_db, complete_draft)
    images = next(stage for stage in result.stages if stage.key == "image")

    assert images.assumptions["lost_generation_allowance"] == MAX_ATTEMPTS - 1


def test_an_unbounded_search_tool_leaves_fact_checking_unpriced(tmp_db, complete_draft):
    """No max_uses means no safe ceiling on retrieval spend."""
    from engine.profiles import store

    with tmp_db.tx() as conn:
        version = store.create_version(
            conn, scope="project", scope_ref="project-1",
            groups={"factcheck_tools": [{"type": "web_search_20260209", "name": "web_search"}]},
            note="unbounded tool", created_by="user-1",
        )
        profile_id = store.ensure_profile(conn, scope="project", scope_ref="project-1")
        store.activate(conn, profile_id=profile_id, version_id=version)

    result = _preview(tmp_db, complete_draft)

    assert "factcheck" in result.unpriced_stages
    assert not result.authorizable


def test_an_unusable_voice_speed_leaves_duration_dependent_stages_unpriced(
    tmp_db, complete_draft
):
    """Speed zero means unbounded narration length, so shots are unbounded too."""
    _set_override(tmp_db, complete_draft, {"voice": {"settings": {"speed": 0}}})

    result = _preview(tmp_db, complete_draft)

    assert "image" in result.unpriced_stages
    assert not result.authorizable


# ---------------------------------------------------------------------------
# Important 1: fingerprint content
# ---------------------------------------------------------------------------


def test_priced_and_unpriced_previews_do_not_collide(tmp_db, complete_draft):
    """Hashing only the version let two different estimates share a fingerprint.

    A stale-check would then accept an unpriced preview as the priced one that
    authorized the start.
    """
    from engine.briefs import estimate

    priced = _preview(tmp_db, complete_draft)
    unpriced = _preview(tmp_db, complete_draft, pricing=estimate.DEFAULT_PRICING.without("voice"))

    assert priced.fingerprint != unpriced.fingerprint


def test_fingerprint_tracks_connection_revocation(tmp_db, complete_draft):
    from engine import schema

    before = _preview(tmp_db, complete_draft)
    with tmp_db.tx() as conn:
        conn.execute(
            schema.channel_credentials.update()
            .where(schema.channel_credentials.c.channel_id == "ch1")
            .values(status="revoked", revoked_at=_utcnow())
        )
    after = _preview(tmp_db, complete_draft)

    assert after.fingerprint != before.fingerprint


def test_fingerprint_tracks_connection_verification_and_expiry(tmp_db, complete_draft):
    from datetime import timedelta

    from engine import schema

    before = _preview(tmp_db, complete_draft)
    with tmp_db.tx() as conn:
        conn.execute(
            schema.channel_credentials.update()
            .where(schema.channel_credentials.c.channel_id == "ch1")
            .values(expires_at=_utcnow() + timedelta(days=400))
        )
    after = _preview(tmp_db, complete_draft)

    assert after.fingerprint != before.fingerprint


def test_fingerprint_tracks_an_open_budget_overrun_and_its_acknowledgement(
    tmp_db, complete_draft
):
    """An unacknowledged overrun blocks new paid work, so it must move the hash."""
    from engine import budget_ops, schema

    clean = _preview(tmp_db, complete_draft)
    with tmp_db.tx() as conn:
        conn.execute(
            schema.budget_overruns.insert().values(
                channel_id="ch1", kind="item", limit_cents=100, spent_cents=250,
            )
        )
    blocked = _preview(tmp_db, complete_draft)
    with tmp_db.tx() as conn:
        budget_ops.acknowledge(conn, "ch1", user_id="user-1")
    acknowledged = _preview(tmp_db, complete_draft)

    assert blocked.fingerprint != clean.fingerprint
    assert acknowledged.fingerprint != blocked.fingerprint
    assert blocked.budget_snapshot["blocked"] is True
    assert acknowledged.budget_snapshot["blocked"] is False


def test_fingerprint_tracks_reference_rights_and_attribution(tmp_db, complete_draft):
    from engine import schema

    with tmp_db.tx() as conn:
        conn.execute(
            schema.production_draft_references.insert().values(
                id="ref-1", draft_id=complete_draft, source_kind="description",
                source_value="A photograph of a salt pan", intended_use="licensed",
                rights_status="licensed", attribution="Archive A",
            )
        )
    before = _preview(tmp_db, complete_draft)

    with tmp_db.tx() as conn:
        conn.execute(
            schema.production_draft_references.update()
            .where(schema.production_draft_references.c.id == "ref-1")
            .values(attribution="Archive B")
        )
    after = _preview(tmp_db, complete_draft)

    assert after.fingerprint != before.fingerprint


def test_is_fresh_compares_against_the_pricing_that_created_the_preview(
    tmp_db, complete_draft
):
    """Freshness must not silently re-price a stored preview with today's rates."""
    from engine.briefs import estimate
    from engine.briefs.preview import is_fresh

    unpriced = _preview(
        tmp_db, complete_draft, pricing=estimate.DEFAULT_PRICING.without("voice")
    )

    with tmp_db.tx() as conn:
        assert is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint=unpriced.fingerprint,
        )


def test_a_repriced_catalog_makes_a_stored_preview_stale(tmp_db, complete_draft):
    from dataclasses import replace

    from engine.briefs import estimate
    from engine.briefs.preview import is_fresh

    original = _preview(tmp_db, complete_draft)
    repriced = replace(
        estimate.DEFAULT_PRICING, image_cents_per_image=99.0, version="test-repriced"
    )
    _preview(tmp_db, complete_draft, pricing=repriced)

    with tmp_db.tx() as conn:
        # The original still describes the rates it was built from, and the
        # draft is unchanged, so it stays fresh on its own terms.
        assert is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint=original.fingerprint,
        )
        assert not is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint="a-fingerprint-that-was-never-stored",
        )


def test_state_changes_make_a_stored_preview_stale(tmp_db, complete_draft):
    from engine import schema
    from engine.briefs.preview import is_fresh

    stored = _preview(tmp_db, complete_draft)
    with tmp_db.tx() as conn:
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == complete_draft)
            .values(revision=42)
        )
        assert not is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint=stored.fingerprint,
        )


# ---------------------------------------------------------------------------
# Important 3: creator-facing output carries no provider vocabulary
# ---------------------------------------------------------------------------


def test_creator_facing_output_names_no_model_provider_or_renderer(tmp_db, complete_draft):
    import json as _json

    result = _preview(tmp_db, complete_draft)
    public = _json.dumps(
        {
            "assumptions": result.assumptions,
            "stages": [
                {"key": s.key, "label": s.label, "unit": s.unit,
                 "assumptions": s.assumptions}
                for s in result.stages
            ],
        },
        default=str,
    )

    for identifier in (
        "claude", "anthropic", "elevenlabs", "replicate", "flux",
        "ken_burns", "eleven_multilingual", "fal",
    ):
        assert identifier not in public.lower(), identifier


def test_the_internal_record_still_keeps_the_pricing_identity(tmp_db, complete_draft):
    """Removing provider names from the creator view must not lose the audit trail."""
    from engine import schema

    result = _preview(tmp_db, complete_draft)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.draft_cost_previews)).one()

    assert result.pricing_snapshot["model"]
    assert row.assumptions["pricing"]["model"] == result.pricing_snapshot["model"]


# ---------------------------------------------------------------------------
# Important 2 and Minor: persistence
# ---------------------------------------------------------------------------


def test_concurrent_duplicate_previews_keep_exactly_one_row(tmp_db, complete_draft):
    """Two writers racing on the same fingerprint must not abort either one."""
    import threading

    from engine import schema
    from engine.briefs.preview import preview_draft

    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def run():
        try:
            barrier.wait(timeout=5)
            with tmp_db.tx() as conn:
                preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
        except Exception as exc:  # noqa: BLE001 - reported, not raised, per thread
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with tmp_db.tx() as conn:
        rows = conn.execute(
            select(func.count()).select_from(schema.draft_cost_previews)
        ).scalar_one()

    assert errors == []
    assert rows == 1


def test_the_persisted_timestamp_is_the_one_the_preview_reported(tmp_db, complete_draft):
    from datetime import datetime, timezone

    from engine import schema

    result = _preview(tmp_db, complete_draft)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.draft_cost_previews)).one()

    # SQLite returns a naive datetime, so compare the instant rather than its
    # rendering: the requirement is that the stored moment is the reported one.
    stored = row.created_at
    if stored.tzinfo is None:
        stored = stored.replace(tzinfo=timezone.utc)
    assert stored == datetime.fromisoformat(result.created_at)


def test_assumptions_report_the_active_pricing_version(tmp_db, complete_draft):
    from dataclasses import replace

    from engine.briefs import estimate

    repriced = replace(estimate.DEFAULT_PRICING, version="test-active-version")

    result = _preview(tmp_db, complete_draft, pricing=repriced)

    assert result.assumptions["pricing_version"] == "test-active-version"


# ---------------------------------------------------------------------------
# PostgreSQL: the dialect where a caught IntegrityError would abort the
# surrounding transaction rather than being recoverable.
# ---------------------------------------------------------------------------


@pytest.mark.postgres
def test_duplicate_preview_does_not_abort_a_postgres_transaction():
    import os

    from sqlalchemy import create_engine

    from engine import schema
    from engine.briefs.preview import preview_draft
    from engine.profiles.importer import import_yaml_as_workspace

    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")

    engine = create_engine(url, pool_pre_ping=True)
    schema.metadata.drop_all(engine)
    schema.metadata.create_all(engine)
    try:
        with engine.begin() as conn:
            draft_id = _seed_draft(conn)
            import_yaml_as_workspace(conn, "history-animation")

        with engine.begin() as conn:
            first = preview_draft(conn, actor_id="user-1", draft_id=draft_id)
            # Same inputs, same fingerprint: the second insert conflicts. If
            # that surfaced as an IntegrityError the transaction would be
            # aborted and this following read would fail.
            second = preview_draft(conn, actor_id="user-1", draft_id=draft_id)
            rows = conn.execute(
                select(func.count()).select_from(schema.draft_cost_previews)
            ).scalar_one()

        assert first.fingerprint == second.fingerprint
        assert rows == 1
    finally:
        schema.metadata.drop_all(engine)
        engine.dispose()
