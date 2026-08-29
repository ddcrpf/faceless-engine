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
def complete_draft(tmp_db, monkeypatch):
    from engine import profiles

    monkeypatch.setattr(
        profiles, "resolve_for_project", lambda conn, project_id, **kw: _golden_config()
    )
    with tmp_db.tx() as conn:
        draft_id = _seed_draft(conn)
    return draft_id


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


def test_shot_count_follows_duration_and_the_recipe_density(config, brief):
    from engine.briefs.estimate import estimate_stage_bounds

    stages = {stage.key: stage for stage in estimate_stage_bounds(config, brief)}
    images = stages["image"]

    # 45s at 11 shots/minute, and the assumption is stated rather than implied.
    assert images.units == 8
    assert images.assumptions["shots"] == 8


def test_a_longer_video_costs_more(config, brief):
    from engine.briefs.estimate import estimate_stage_bounds

    raw = dict(config.raw)
    raw["production"] = {**raw["production"], "target_duration_s": 90}
    longer = type(config)(config.project_id, raw, "hash-long", {})

    short_total = sum(s.high_cents for s in estimate_stage_bounds(config, brief))
    long_total = sum(s.high_cents for s in estimate_stage_bounds(longer, brief))

    assert long_total > short_total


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


def test_fingerprint_covers_every_freshness_input(tmp_db, complete_draft, deny_network):
    """Each input the specification names must be able to move the fingerprint.

    A fingerprint that ignores one of them would call a stale preview fresh and
    let a changed price or a revoked connection through the start gate.
    """
    from engine.briefs.preview import fingerprint_inputs

    with tmp_db.tx() as conn:
        inputs = fingerprint_inputs(conn, actor_id="user-1", draft_id=complete_draft)

    assert {
        "draft_revision",
        "effective_config_hash",
        "selected_options",
        "references",
        "pricing_version",
        "connection_verified_at",
        "budget_snapshot",
    } <= set(inputs)


@pytest.mark.parametrize(
    "field",
    [
        "draft_revision",
        "effective_config_hash",
        "selected_options",
        "references",
        "pricing_version",
        "connection_verified_at",
        "budget_snapshot",
    ],
)
def test_changing_any_freshness_input_changes_the_fingerprint(
    tmp_db, complete_draft, deny_network, field
):
    from engine.briefs.preview import compute_fingerprint, fingerprint_inputs

    with tmp_db.tx() as conn:
        inputs = fingerprint_inputs(conn, actor_id="user-1", draft_id=complete_draft)

    baseline = compute_fingerprint(inputs)
    changed = compute_fingerprint({**inputs, field: "something-else"})

    assert baseline != changed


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


def test_preview_resolves_the_real_project_configuration(tmp_db, deny_network, deny_spend):
    """The other tests stub profile resolution to stay hermetic.

    This one does not: it is the only check that `preview_draft` calls the real
    resolver correctly and can price whatever that returns.
    """
    from engine.briefs.preview import preview_draft
    from engine.profiles.importer import import_yaml_as_workspace

    with tmp_db.tx() as conn:
        draft_id = _seed_draft(conn)
        import_yaml_as_workspace(conn, "history-animation")
        result = preview_draft(conn, actor_id="user-1", draft_id=draft_id)

    assert result.high_cents > 0
    assert result.unpriced_stages == []
    assert result.assumptions["shots"] > 0
    assert result.assumptions["pricing_version"]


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
