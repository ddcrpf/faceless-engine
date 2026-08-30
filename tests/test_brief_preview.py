"""Cost preview contracts.

Preview is the one place the product tells a creator what a production will
cost, and it must do so without spending anything to find out. Two properties
carry that promise: nothing paid is called, and nothing that cannot be priced
is quietly folded into a number the creator would then authorize.
"""

from __future__ import annotations

import json
import pathlib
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


def _stored_stage(tmp_db, fingerprint, key):
    """One stage from the persisted internal record."""
    from engine import schema

    with tmp_db.tx() as conn:
        row = conn.execute(
            select(schema.draft_cost_previews).where(
                schema.draft_cost_previews.c.fingerprint == fingerprint
            )
        ).one()
    return next(stage for stage in row.stage_breakdown if stage["key"] == key)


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


def test_stage_bounds_cover_every_paid_stage_of_the_recipe(config, brief):
    from engine.briefs.estimate import estimate_stage_bounds

    stages = {stage.key: stage for stage in estimate_stage_bounds(config, brief)}

    assert {"script", "factcheck", "voice", "shot_plan", "image", "render"} <= set(stages)
    for stage in stages.values():
        assert stage.low_cents <= stage.likely_cents <= stage.high_cents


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


def test_item_override_raises_the_estimate_through_the_real_resolver(tmp_db, complete_draft):
    """The override is the creator's own cost lever.

    Resolving only project and stream scope dropped it silently, so a creator
    could triple the script length and see the same number.
    """
    base = _preview(tmp_db, complete_draft)
    _set_override(tmp_db, complete_draft, {"prompts": {"target_words": 400}})
    overridden = _preview(tmp_db, complete_draft)

    # Costs are all zero while the stages are unpriced, so the override proves
    # itself through the quantities it drives and through the identity of the
    # configuration that was resolved.
    assert base.assumptions["target_words"] != 400
    assert overridden.assumptions["target_words"] == 400
    assert overridden.assumptions["script_characters"] > base.assumptions["script_characters"]
    assert overridden.fingerprint != base.fingerprint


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
    assert blocked.budget["blocked"] is True
    assert acknowledged.budget["blocked"] is False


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


# ---------------------------------------------------------------------------
# A stage prices from the unit the workers enforce, and from nothing else
# ---------------------------------------------------------------------------
#
# The bound has to hold against what the code actually permits, not against a
# typical run. These stages became priceable when `engine/production_units.py`
# started refusing the call that would exceed the unit; each assertion below is
# the arithmetic of that same ceiling, so a loosened limit changes the price.


def test_voice_is_priced_from_the_enforced_script_length(tmp_db, complete_draft):
    """Voice bills per character, and the writing stage refuses a longer script."""
    import math

    from engine import production_units
    from engine.briefs import estimate

    config = _golden_config()
    result = _preview(tmp_db, complete_draft)
    voice = next(stage for stage in result.stages if stage.key == "voice")
    characters = production_units.enforced_script_characters(config.raw)

    assert voice.priced is True
    assert voice.units == characters
    assert voice.high_cents == math.ceil(characters * estimate.VOICE_CENTS_PER_CHAR)
    assert "voice" not in result.unpriced_stages


def test_images_are_priced_from_the_enforced_image_count(tmp_db, complete_draft):
    """Shots follow narration, and the narration has an enforced running time."""
    import math

    from engine import production_units
    from engine.briefs import estimate

    config = _golden_config()
    result = _preview(tmp_db, complete_draft)
    image = next(stage for stage in result.stages if stage.key == "image")
    images = production_units.enforced_image_count(config.raw)

    assert image.priced is True
    assert image.units == images
    assert image.high_cents == math.ceil(images * estimate.IMAGE_CENTS_PER_IMAGE)
    assert images <= production_units.MAX_SHOTS


def test_an_unenforceable_research_budget_leaves_fact_checking_unpriced(
    tmp_db, complete_draft
):
    """A search tool with no `max_uses` puts the pass ceiling out of reach."""
    from engine.briefs import estimate

    config = _golden_config()
    unbounded = dict(config.raw)
    unbounded["factcheck_tools"] = [
        {"type": "web_search_20260209", "name": "web_search"}
    ]

    assert estimate.factcheck_pass_cents(config.raw) is not None
    assert estimate.factcheck_pass_cents(unbounded) is None


def test_an_unknown_model_leaves_language_stages_unpriced_rather_than_raising(
    tmp_db, complete_draft
):
    """A missing price is an unpriced stage, not an exception out of preview."""
    from dataclasses import replace

    from engine.briefs import estimate

    unknown = replace(estimate.DEFAULT_PRICING, model="a-model-nobody-priced")

    result = _preview(tmp_db, complete_draft, pricing=unknown)

    assert {"script", "factcheck", "shot_plan"} <= set(result.unpriced_stages)
    assert not result.authorizable


def test_render_remains_priced_because_it_calls_no_provider(tmp_db, complete_draft):
    result = _preview(tmp_db, complete_draft)
    render = next(stage for stage in result.stages if stage.key == "render")

    assert render.priced is True
    assert render.high_cents == 0


def test_a_draft_with_an_unpriceable_stage_still_cannot_authorize_a_start(
    tmp_db, complete_draft
):
    """Fail-closed behaviour survives: a stage without a ceiling blocks a start.

    Kept as a test rather than a note, because the reason a start is allowed
    now is that every stage has an enforced unit -- not that the gate was
    relaxed.
    """
    from engine.briefs import estimate

    bounded = _preview(tmp_db, complete_draft)
    assert bounded.authorizable
    assert bounded.problems == []

    result = _preview(
        tmp_db, complete_draft, pricing=estimate.DEFAULT_PRICING.without("voice")
    )

    assert not result.authorizable
    assert any(problem.code == "cost.unpriced_stage" for problem in result.problems)


def test_a_longer_script_raises_the_quantities_a_creator_is_shown(
    tmp_db, complete_draft
):
    """No cents move while the stages are unpriced, but the drivers must."""
    base = _preview(tmp_db, complete_draft)
    _set_override(tmp_db, complete_draft, {"prompts": {"target_words": 900}})
    longer = _preview(tmp_db, complete_draft)

    assert longer.assumptions["script_characters"] > base.assumptions["script_characters"]
    assert (
        longer.assumptions["estimated_narration_seconds"]
        > base.assumptions["estimated_narration_seconds"]
    )
    assert longer.assumptions["planned_shots"] > base.assumptions["planned_shots"]


# ---------------------------------------------------------------------------
# Round 2 Important 1: freshness must fail closed
# ---------------------------------------------------------------------------


def test_repricing_stales_a_stored_preview(tmp_db, complete_draft):
    """The previous round had this backwards.

    Substituting the stored snapshot meant a rate change could never stale a
    preview, which is exactly the case an authorization has to catch.
    """
    from dataclasses import replace

    from engine.briefs import estimate
    from engine.briefs.preview import is_fresh

    stored = _preview(tmp_db, complete_draft)

    with tmp_db.tx() as conn:
        assert is_fresh(conn, actor_id="user-1", draft_id=complete_draft,
                        fingerprint=stored.fingerprint)

    repriced = replace(estimate.DEFAULT_PRICING, image_cents_per_image=99.0)
    with tmp_db.tx() as conn:
        assert not is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint=stored.fingerprint, pricing=repriced,
        )


def test_natural_credential_expiry_stales_a_stored_preview(tmp_db, complete_draft):
    """Nothing changes in the database; the deadline simply passes."""
    from datetime import timedelta

    from engine import schema
    from engine.briefs.preview import is_fresh

    expiry = _utcnow() + timedelta(hours=1)
    with tmp_db.tx() as conn:
        conn.execute(
            schema.channel_credentials.update()
            .where(schema.channel_credentials.c.channel_id == "ch1")
            .values(expires_at=expiry)
        )

    stored = _preview(tmp_db, complete_draft, now=_utcnow())

    with tmp_db.tx() as conn:
        assert is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint=stored.fingerprint, now=_utcnow(),
        )
        assert not is_fresh(
            conn, actor_id="user-1", draft_id=complete_draft,
            fingerprint=stored.fingerprint, now=expiry + timedelta(minutes=1),
        )


def test_fingerprint_tracks_the_estimator_version(tmp_db, complete_draft):
    """A changed formula is a changed estimate even at identical prices."""
    from engine.briefs import estimate
    from engine.briefs.preview import compute_fingerprint, fingerprint_inputs

    with tmp_db.tx() as conn:
        inputs = fingerprint_inputs(conn, actor_id="user-1", draft_id=complete_draft)

    assert inputs["estimator"]["version"] == estimate.ESTIMATOR_VERSION
    moved = {**inputs, "estimator": {**inputs["estimator"], "version": "other"}}
    assert compute_fingerprint(moved) != compute_fingerprint(inputs)


def test_fingerprint_tracks_cost_driving_worker_limits(tmp_db, complete_draft):
    """Raising a retry budget or an output ceiling changes what a start risks."""
    from engine.briefs.preview import compute_fingerprint, fingerprint_inputs

    with tmp_db.tx() as conn:
        inputs = fingerprint_inputs(conn, actor_id="user-1", draft_id=complete_draft)

    limits = inputs["estimator"]["limits"]
    assert {
        "max_stage_attempts",
        "max_continuations",
        "fact_check_passes",
        "numeric_ranges",
        "enforced_units",
    } <= set(limits)

    for key in limits:
        moved = {
            **inputs,
            "estimator": {
                **inputs["estimator"],
                "limits": {**limits, key: "changed"},
            },
        }
        assert compute_fingerprint(moved) != compute_fingerprint(inputs), key


# ---------------------------------------------------------------------------
# Round 2 Important 2: replay returns the persisted winner
# ---------------------------------------------------------------------------


def test_a_replayed_preview_returns_the_persisted_winner(tmp_db, complete_draft):
    """The second call must not return a freshly built object.

    Its timestamp and totals would differ from the row a start will later cite,
    so the creator would authorize against something that was never stored.
    """
    from datetime import timedelta

    first_at = _utcnow()
    first = _preview(tmp_db, complete_draft, now=first_at)
    second = _preview(tmp_db, complete_draft, now=first_at + timedelta(minutes=5))

    assert second.fingerprint == first.fingerprint
    assert second.created_at == first.created_at
    assert (second.low_cents, second.likely_cents, second.high_cents) == (
        first.low_cents, first.likely_cents, first.high_cents,
    )


def test_concurrent_replay_returns_one_stored_preview(tmp_db, complete_draft):
    import threading

    from engine import schema
    from engine.briefs.preview import preview_draft

    results = []
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def run():
        try:
            barrier.wait(timeout=5)
            with tmp_db.tx() as conn:
                results.append(
                    preview_draft(conn, actor_id="user-1", draft_id=complete_draft)
                )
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
    assert len({result.created_at for result in results}) == 1
    assert len({result.high_cents for result in results}) == 1


def test_a_fingerprint_that_disagrees_with_its_stored_row_fails_closed(
    tmp_db, complete_draft
):
    """Same fingerprint, different numbers, means one of them is wrong.

    Returning either would authorize a start against an estimate nobody
    computed, so the preview refuses instead of picking.
    """
    from engine import schema
    from engine.briefs.preview import PreviewConflict, preview_draft

    stored = _preview(tmp_db, complete_draft)

    with tmp_db.tx() as conn:
        conn.execute(
            schema.draft_cost_previews.update()
            .where(schema.draft_cost_previews.c.fingerprint == stored.fingerprint)
            .values(high_cents=stored.high_cents + 500)
        )

    with tmp_db.tx() as conn, pytest.raises(PreviewConflict):
        preview_draft(conn, actor_id="user-1", draft_id=complete_draft)


# ---------------------------------------------------------------------------
# Round 2 Important 3: the creator-facing preview carries no internals
# ---------------------------------------------------------------------------


def test_the_creator_preview_exposes_no_internal_pricing_or_worker_vocabulary(
    tmp_db, complete_draft
):
    import json as _json

    result = _preview(tmp_db, complete_draft)

    assert not hasattr(result, "pricing_snapshot")
    public = _json.dumps(result.as_creator_payload(), default=str).lower()
    for internal in (
        "claude", "anthropic", "elevenlabs", "replicate", "flux", "ken_burns",
        "token", "continuation", "max_calls", "attempt", "context",
        "overrun_id", "model",
    ):
        assert internal not in public, internal


def test_budget_status_is_safe_and_free_of_row_identifiers(tmp_db, complete_draft):
    from engine import schema

    with tmp_db.tx() as conn:
        conn.execute(
            schema.budget_overruns.insert().values(
                channel_id="ch1", kind="item", limit_cents=100, spent_cents=250,
            )
        )

    result = _preview(tmp_db, complete_draft)
    budget = result.as_creator_payload()["budget"]

    assert budget["blocked"] is True
    assert "open_overrun_ids" not in budget
    assert set(budget) <= {
        "blocked", "reason", "monthly_limit_cents",
        "remaining_cents", "item_limit_cents",
    }


def test_the_internal_record_holds_the_pricing_and_limit_evidence(tmp_db, complete_draft):
    """Removing internals from the creator view must not lose the audit trail."""
    from engine import schema

    _preview(tmp_db, complete_draft)

    with tmp_db.tx() as conn:
        row = conn.execute(select(schema.draft_cost_previews)).one()

    assert row.assumptions["pricing"]["model"]
    assert row.assumptions["estimator"]["limits"]["max_continuations"]
    assert row.assumptions["creator"]


def test_unpriced_stages_are_named_and_contribute_nothing(tmp_db, complete_draft):
    """An unpriced stage adds nothing to the totals and is reported by name."""
    from engine.briefs import estimate

    result = _preview(
        tmp_db, complete_draft, pricing=estimate.DEFAULT_PRICING.without("voice")
    )

    unpriced = [stage for stage in result.stages if not stage.priced]
    assert {stage.key for stage in unpriced} == set(result.unpriced_stages)
    for stage in unpriced:
        assert (stage.low_cents, stage.likely_cents, stage.high_cents) == (0, 0, 0)
    assert result.high_cents == sum(
        stage.high_cents for stage in result.stages if stage.priced
    )
    assert [problem.code for problem in result.problems] == ["cost.unpriced_stage"]


def test_an_unpriced_preview_blocks_the_start_gate(tmp_db, complete_draft):
    """Proved against the validator that actually gates a start."""
    from datetime import datetime, timedelta, timezone

    from engine.briefs import estimate
    from engine.briefs.validation import DraftValidationContext, validate_draft

    preview = _preview(
        tmp_db, complete_draft, pricing=estimate.DEFAULT_PRICING.without("image")
    )

    context = DraftValidationContext(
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

    assert "cost.unpriced_stage" in {p.code for p in validate_draft(context)}


def test_language_stages_are_priced_from_their_enforced_call_ceilings(
    tmp_db, complete_draft
):
    """Not from a provider-cost model: from limits this repository refuses to cross.

    Writing and shot planning make one request each, whose input the worker
    refuses past a byte ceiling and whose output the provider caps at
    `max_tokens`. Fact-checking runs a retrieval loop nobody can count in
    advance, so its unit is the spend of the pass and the transport stops
    before the request that would cross it.
    """
    import math

    from engine import production_units
    from engine.briefs import estimate

    result = _preview(tmp_db, complete_draft)
    stages = {stage.key: stage for stage in result.stages}

    for key in ("script", "factcheck", "shot_plan"):
        assert stages[key].priced is True, key
        assert stages[key].unpriced_reason is None, key
        assert key not in result.unpriced_stages

    assert stages["script"].high_cents == math.ceil(
        production_units.SCRIPT_PASSES * estimate.script_call_cents()
    )
    assert stages["shot_plan"].high_cents == math.ceil(estimate.shot_plan_call_cents())
    assert stages["factcheck"].high_cents == math.ceil(
        production_units.FACT_CHECK_PASSES * production_units.FACTCHECK_MAX_PASS_CENTS
    )


def test_nothing_is_priced_from_a_provider_context_catalog():
    """The catalog that produced the unsafe bound is gone, not just unused."""
    from engine import llm as llm_mod
    from engine.briefs import estimate

    assert not hasattr(llm_mod, "MODEL_CONTEXT_TOKENS")
    source = pathlib.Path(estimate.__file__).read_text()
    assert "MODEL_CONTEXT_TOKENS" not in source
    assert "input_tokens_ceiling" not in source


def test_every_paid_stage_is_priced_from_an_enforced_unit(tmp_db, complete_draft):
    """The condition Task 8 had to meet before any start could be authorized."""
    from engine import production_units

    result = _preview(tmp_db, complete_draft)

    assert all(stage.priced for stage in result.stages)
    assert result.unpriced_stages == []
    assert 0 < result.low_cents <= result.likely_cents <= result.high_cents
    assert result.authorizable
    assert result.problems == []
    assert set(production_units.ENFORCED_UNITS) >= {
        "script_characters",
        "narration_seconds",
        "shot_count",
        "image_count",
    }


# ---------------------------------------------------------------------------
# Round 3 Important 1: replay verifies every deterministic field
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("draft_revision", 99),
        ("stage_breakdown", [{"key": "tampered"}]),
        ("assumptions", {"creator": {"target_words": 1}}),
        ("unpriced_stages", ["voice"]),
        ("currency", "EUR"),
        ("budget_snapshot", {"blocked": False}),
        ("likely_cents", 4321),
    ],
)
def test_replay_rejects_any_deterministic_field_that_disagrees(
    tmp_db, complete_draft, column, value
):
    """Totals alone were not enough.

    Two estimates sharing a fingerprint must agree on everything the inputs
    determine, or the stored row is not the estimate the creator is shown.
    """
    from engine import schema
    from engine.briefs.preview import PreviewConflict, preview_draft

    stored = _preview(tmp_db, complete_draft)
    with tmp_db.tx() as conn:
        conn.execute(
            schema.draft_cost_previews.update()
            .where(schema.draft_cost_previews.c.fingerprint == stored.fingerprint)
            .values(**{column: value})
        )

    with tmp_db.tx() as conn, pytest.raises(PreviewConflict):
        preview_draft(conn, actor_id="user-1", draft_id=complete_draft)


def test_replay_ignores_the_generated_id_and_the_winning_timestamp(
    tmp_db, complete_draft
):
    """Those two are expected to differ; everything else is not."""
    from datetime import timedelta

    first_at = _utcnow()
    first = _preview(tmp_db, complete_draft, now=first_at)
    replay = _preview(tmp_db, complete_draft, now=first_at + timedelta(hours=3))

    assert replay.created_at == first.created_at
    assert replay.fingerprint == first.fingerprint


# ---------------------------------------------------------------------------
# Round 3 Important 2: one coherent resolution per computation
# ---------------------------------------------------------------------------


def test_the_effective_configuration_is_resolved_once_per_preview(
    tmp_db, complete_draft, monkeypatch
):
    """Resolving twice can straddle a concurrent profile change.

    Under READ COMMITTED the second resolution may see a different layer stack,
    so the estimate, the content hash, and the fingerprint would describe
    different configurations.
    """
    from engine import profiles

    calls = []
    original = profiles.resolve_for_draft

    def counting(conn, project_id, **kwargs):
        calls.append(project_id)
        return original(conn, project_id, **kwargs)

    monkeypatch.setattr(profiles, "resolve_for_draft", counting)
    _preview(tmp_db, complete_draft)

    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Round 3 Important 3: numeric input is bounded, never materialized
# ---------------------------------------------------------------------------


def test_an_absurd_word_count_neither_allocates_nor_hangs(tmp_db, complete_draft):
    """A configured size must never become the length of a real string.

    Building `"x" * (words * chars_per_word)` turned a number in configuration
    into gigabytes of memory. This test previously killed the whole run.
    """
    import time

    _set_override(tmp_db, complete_draft, {"prompts": {"target_words": 10**9}})

    started = time.monotonic()
    result = _preview(tmp_db, complete_draft)
    elapsed = time.monotonic() - started

    assert elapsed < 5
    assert not result.authorizable


@pytest.mark.parametrize(
    "override",
    [
        {"prompts": {"target_words": -5}},
        {"prompts": {"target_words": 10**12}},
        {"visual": {"shots_per_minute": -1}},
        {"visual": {"shots_per_minute": 10**9}},
        {"voice": {"settings": {"speed": -2}}},
        {"voice": {"settings": {"speed": 10**6}}},
        {"prompts": {"target_words": "not a number"}},
    ],
)
def test_out_of_range_configuration_produces_a_stable_result(
    tmp_db, complete_draft, override
):
    """Malformed input is a reported condition, not a crash or a wild number."""
    _set_override(tmp_db, complete_draft, override)

    result = _preview(tmp_db, complete_draft)

    assert result.low_cents <= result.likely_cents <= result.high_cents
    assert not result.authorizable
    assert result.assumptions["configuration_valid"] is False
    for stage in result.stages:
        assert stage.low_cents <= stage.likely_cents <= stage.high_cents


def test_bounds_stay_ordered_for_every_accepted_configuration(tmp_db, complete_draft):
    for override in (
        {},
        {"prompts": {"target_words": 1}},
        {"prompts": {"target_words": 20_000}},
        {"visual": {"shots_per_minute": 1}},
        {"voice": {"settings": {"speed": 0.25}}},
        {"voice": {"settings": {"speed": 4}}},
    ):
        _set_override(tmp_db, complete_draft, override)
        result = _preview(tmp_db, complete_draft)
        assert result.low_cents <= result.likely_cents <= result.high_cents, override
        assert result.assumptions["configuration_valid"] is True, override


# ---------------------------------------------------------------------------
# Round 3 Minor
# ---------------------------------------------------------------------------


def test_estimate_tokens_is_arithmetic_and_ratio_sensitive():
    """Replaces an assertion that only compared two calls to the same helper."""
    from engine.llm import estimate_tokens

    assert estimate_tokens("a" * 400) == 100
    assert estimate_tokens("a" * 400, chars_per_token=2) == 200
    assert estimate_tokens("a" * 400, chars_per_token=1) == 400
    assert estimate_tokens("") == 0
    assert estimate_tokens("abc", chars_per_token=0) == 0


def test_the_freshness_docstring_describes_current_behaviour():
    """The module header still claimed the behaviour that was corrected away."""
    from engine.briefs import preview

    header = preview.__doc__.lower()
    assert "rather than today" not in header
    assert "current" in header
