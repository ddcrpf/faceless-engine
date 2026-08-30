"""Spend authorization at every point production can reach a paid provider.

The cases here are derived from the call sites that spend money, not from the
guard that protects them: `engine/workers/script.py` (draft and revision),
`engine/workers/factcheck.py`, `engine/workers/voicing.py`, and
`engine/workers/visualizing.py` (shot planning and one call per image).
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from tests.brief_production_helpers import force_state, spend, state_of, video_row

pytest_plugins = (
    "tests.brief_start_fixtures",
    "tests.brief_production_fixtures",
)

STAGE_FOR_PROVIDER = {
    "voice": {"voice"},
    "image": {"image"},
    "language": {"script", "factcheck", "shot_plan"},
}


def assert_authorized_immediately_before_every_provider_call(events):
    providers = [index for index, (kind, _) in enumerate(events) if kind == "provider"]
    assert providers, f"no provider call was exercised: {events}"
    for index in providers:
        assert index > 0, f"provider call with no preceding event: {events}"
        previous_kind, previous_stage = events[index - 1]
        provider = events[index][1]
        assert previous_kind == "authorized", (
            f"{provider} call at {index} was not preceded by an authorization: {events}"
        )
        assert previous_stage in STAGE_FOR_PROVIDER[provider], (
            f"{provider} call authorized as {previous_stage!r}: {events}"
        )


def drive(db, video_id, *, ticks=1):
    from engine import pipeline
    from engine.renderers import ken_burns  # noqa: F401
    from engine.workers import (  # noqa: F401
        factcheck,
        rendering,
        script,
        visualizing,
        voicing,
    )

    for _ in range(ticks):
        pipeline.tick(limit=1, ticker_id="task8")


# --------------------------------------------------------------------------
# Every paid call site rechecks authorization immediately before spending
# --------------------------------------------------------------------------


def test_writing_authorizes_immediately_before_the_writer_call(
    started_production, paid_transports
):
    db, video_id, _ = started_production
    drive(db, video_id, ticks=2)
    assert_authorized_immediately_before_every_provider_call(paid_transports)
    assert ("authorized", "script") in paid_transports


def test_a_retried_writing_attempt_authorizes_again_before_its_second_call(
    started_production, paid_transports, monkeypatch
):
    from engine import llm as llm_mod
    from tests.brief_production_helpers import clear_backoff

    db, video_id, _ = started_production
    fake = llm_mod.default()
    real = fake.complete
    failures = {"left": 1}

    def flaky(prompt, **kwargs):
        if failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("anthropic refused")
        return real(prompt, **kwargs)

    monkeypatch.setattr(fake, "complete", flaky)
    drive(db, video_id, ticks=2)
    clear_backoff(db, video_id)
    drive(db, video_id, ticks=1)

    stages = [stage for kind, stage in paid_transports if kind == "authorized"]
    assert stages.count("script") == 2
    assert_authorized_immediately_before_every_provider_call(paid_transports)
    assert state_of(db, video_id) == "fact_checking"


def test_fact_check_authorizes_separately_from_writing(started_production, paid_transports):
    db, video_id, _ = started_production
    drive(db, video_id, ticks=3)
    assert_authorized_immediately_before_every_provider_call(paid_transports)
    assert ("authorized", "factcheck") in paid_transports


def test_script_revision_authorizes_before_rewriting_and_before_rechecking(
    started_production, paid_transports
):
    from engine import pipeline
    from engine.states import State

    db, video_id, _ = started_production
    drive(db, video_id, ticks=3)
    assert state_of(db, video_id) == State.SCRIPT_REVIEW.value

    paid_transports.clear()
    pipeline.gate_action(video_id, "revise", note="tighten the opening")
    drive(db, video_id, ticks=2)

    assert_authorized_immediately_before_every_provider_call(paid_transports)
    assert [stage for kind, stage in paid_transports if kind == "authorized"] == [
        "script",
        "factcheck",
    ]


def test_voicing_authorizes_immediately_before_the_narration_call(
    started_production, paid_transports
):
    from engine import pipeline

    db, video_id, _ = started_production
    drive(db, video_id, ticks=3)
    pipeline.gate_action(video_id, "approve")
    paid_transports.clear()
    drive(db, video_id, ticks=2)

    assert ("provider", "voice") in paid_transports
    assert_authorized_immediately_before_every_provider_call(paid_transports)


def test_revoicing_authorizes_again_before_the_second_narration_call(
    started_production, paid_transports
):
    from engine import pipeline

    db, video_id, _ = started_production
    drive(db, video_id, ticks=3)
    pipeline.gate_action(video_id, "approve")
    drive(db, video_id, ticks=2)

    paid_transports.clear()
    pipeline.gate_action(video_id, "re_voice")
    drive(db, video_id, ticks=1)

    assert ("provider", "voice") in paid_transports
    assert_authorized_immediately_before_every_provider_call(paid_transports)


def test_visualizing_authorizes_before_the_planner_and_before_every_image(
    started_production, paid_transports
):
    from engine import pipeline

    db, video_id, _ = started_production
    drive(db, video_id, ticks=3)
    pipeline.gate_action(video_id, "approve")
    drive(db, video_id, ticks=2)
    pipeline.gate_action(video_id, "approve")

    paid_transports.clear()
    drive(db, video_id, ticks=1)

    stages = [stage for kind, stage in paid_transports if kind == "authorized"]
    images = [1 for kind, name in paid_transports if kind == "provider" and name == "image"]
    assert stages.count("shot_plan") == 1
    assert images
    assert stages.count("image") == len(images)
    assert_authorized_immediately_before_every_provider_call(paid_transports)


def test_revisualizing_reauthorizes_every_regenerated_image(
    started_production, paid_transports
):
    from engine import pipeline

    db, video_id, _ = started_production
    drive(db, video_id, ticks=3)
    pipeline.gate_action(video_id, "approve")
    drive(db, video_id, ticks=2)
    pipeline.gate_action(video_id, "approve")
    drive(db, video_id, ticks=1)

    paid_transports.clear()
    force_state(db, video_id, "render_review")
    pipeline.gate_action(video_id, "re_visualize")
    drive(db, video_id, ticks=1)

    assert ("provider", "image") in paid_transports
    assert_authorized_immediately_before_every_provider_call(paid_transports)


# --------------------------------------------------------------------------
# Refusal is a safe hold
# --------------------------------------------------------------------------


def test_exhausted_video_maximum_holds_without_calling_the_writer(
    started_production, paid_transports
):
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, channel_id = started_production
    # Deliberately below the anomaly pause, so only the creator's own captured
    # maximum can be what refuses the call.
    maximum = 100
    assert maximum < authz.single_video_anomaly_cents()
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(authorized_cost_cents=maximum)
        )
    spend(db, channel_id=channel_id, video_id=video_id, cents=maximum)

    drive(db, video_id, ticks=2)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.AUTHORIZATION_REQUIRED
    assert row.attempts == 0
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_single_video_anomaly_pause_stops_a_generously_authorized_video(
    started_production, paid_transports
):
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, channel_id = started_production
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(authorized_cost_cents=100_000)
        )
    spend(
        db,
        channel_id=channel_id,
        video_id=video_id,
        cents=authz.single_video_anomaly_cents(),
    )

    drive(db, video_id, ticks=2)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.ANOMALY_PAUSE
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_remaining_campaign_authorization_stops_a_fresh_video(
    started_production, paid_transports, monkeypatch
):
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, channel_id = started_production
    with db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(authorized_cost_cents=100_000)
        )
    # Isolate the campaign boundary: this case is not about the lower anomaly
    # pause, which has its own test above.
    monkeypatch.setattr(authz, "single_video_anomaly_cents", lambda: 100_000)
    spend(
        db,
        channel_id=channel_id,
        video_id=video_id,
        cents=authz.campaign_authorization_cents(),
    )

    drive(db, video_id, ticks=2)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.CAMPAIGN_EXHAUSTED
    assert row.cost_cents == pytest.approx(authz.campaign_authorization_cents())
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_unpriced_stage_holds_instead_of_calling_the_provider(
    started_production, paid_transports, monkeypatch
):
    from engine import production_authorization as authz
    from engine.briefs import estimate

    db, video_id, _ = started_production
    monkeypatch.setattr(
        estimate, "DEFAULT_PRICING", estimate.DEFAULT_PRICING.without("script")
    )

    drive(db, video_id, ticks=2)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.STAGE_UNPRICED
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_a_hold_does_not_consume_a_retry_or_reach_the_failed_state(
    started_production, paid_transports
):
    db, video_id, channel_id = started_production
    spend(
        db,
        channel_id=channel_id,
        video_id=video_id,
        cents=video_row(db, video_id).authorized_cost_cents,
    )

    for _ in range(6):
        drive(db, video_id, ticks=1)

    row = video_row(db, video_id)
    assert row.attempts == 0
    assert row.state != "failed"
    assert row.hold_reason is not None


# --------------------------------------------------------------------------
# Spend accounting
# --------------------------------------------------------------------------


def test_failed_and_discarded_generations_count_toward_campaign_spend(
    started_production, paid_transports, monkeypatch
):
    from engine import llm as llm_mod
    from engine import production_authorization as authz
    from engine import schema

    db, video_id, channel_id = started_production
    fake = llm_mod.default()

    def billed_failure(prompt, **kwargs):
        raise llm_mod.Truncated(
            "cut off",
            llm_mod.Completion(text="", cost_cents=17.0, model="fake"),
        )

    monkeypatch.setattr(fake, "complete", billed_failure)
    drive(db, video_id, ticks=2)

    with db.tx() as conn:
        recorded = conn.execute(
            select(func.coalesce(func.sum(schema.cost_events.c.cents), 0.0)).where(
                schema.cost_events.c.channel_id == channel_id
            )
        ).scalar_one()
        campaign = authz.campaign_spend_cents(conn, channel_id)
    assert recorded == pytest.approx(17.0)
    assert campaign == pytest.approx(17.0)


# --------------------------------------------------------------------------
# The INR conversion basis
# --------------------------------------------------------------------------


def test_conversion_basis_is_explicit_and_reproducible():
    from engine import production_authorization as authz

    basis = authz.CONVERSION_BASIS
    assert basis.identifier
    assert basis.inr_per_usd > 0
    assert basis.as_of
    assert authz.inr_to_cents(750, basis) == authz.inr_to_cents(750, basis)
    assert authz.single_video_anomaly_cents() == authz.inr_to_cents(
        authz.SINGLE_VIDEO_ANOMALY_INR, basis
    )
    assert authz.campaign_authorization_cents() == authz.inr_to_cents(
        authz.CAMPAIGN_AUTHORIZATION_INR, basis
    )


def test_a_new_rate_never_rewrites_historical_spend(started_production, monkeypatch):
    from dataclasses import replace

    from engine import cost, schema
    from engine import production_authorization as authz

    db, video_id, channel_id = started_production
    spend(db, channel_id=channel_id, video_id=video_id, cents=42.0)
    with db.tx() as conn:
        before = cost.video_total(conn, video_id)
        rows_before = conn.execute(
            select(schema.cost_events.c.cents, schema.cost_events.c.created_at)
        ).all()

    monkeypatch.setattr(
        authz,
        "CONVERSION_BASIS",
        replace(
            authz.CONVERSION_BASIS,
            identifier="test-rate",
            inr_per_usd=authz.CONVERSION_BASIS.inr_per_usd * 2,
        ),
    )

    with db.tx() as conn:
        after = cost.video_total(conn, video_id)
        rows_after = conn.execute(
            select(schema.cost_events.c.cents, schema.cost_events.c.created_at)
        ).all()
    assert after == before == pytest.approx(42.0)
    assert rows_after == rows_before


# --------------------------------------------------------------------------
# Committed spend, discarded work, and the amounts the workers charge
# --------------------------------------------------------------------------


def test_shot_planning_weighs_the_images_it_commits_the_pass_to_buying(
    started_production, paid_transports
):
    from engine import production_authorization as authz
    from engine import schema
    from engine.briefs import estimate
    from engine.states import State

    db, video_id, _ = started_production
    with db.tx() as conn:
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id, n=1, source="ai_draft", body="कहानी एक दो",
                word_count=3, est_duration_s=3.0,
            )
        )
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id, kind="voice", uri="s3://fake/voice.mp3",
                provider="elevenlabs", model_id="m", provider_ref="v",
                duration_s=22.0, bytes=1, cost_cents=0.0,
                params={"word_timestamps": [
                    {"word": "कहानी", "start_s": 0.0, "end_s": 8.0},
                    {"word": "एक", "start_s": 8.0, "end_s": 15.0},
                    {"word": "दो", "start_s": 15.0, "end_s": 22.0},
                ]},
            )
        )
        # Enough for the planner on its own, not enough for the images it plans.
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(authorized_cost_cents=20)
        )
    assert estimate.shot_plan_call_cents() <= 20

    force_state(db, video_id, State.VISUALIZING.value)
    drive(db, video_id, ticks=1)

    row = video_row(db, video_id)
    assert row.hold_reason == authz.AUTHORIZATION_REQUIRED
    assert [event for event in paid_transports if event[0] == "provider"] == []


def test_images_thrown_away_by_a_revisualize_still_count_against_the_campaign(
    started_production, paid_transports
):
    from engine import pipeline, schema
    from engine import production_authorization as authz
    from engine.briefs import estimate

    db, video_id, channel_id = started_production
    drive(db, video_id, ticks=3)
    pipeline.gate_action(video_id, "approve")
    drive(db, video_id, ticks=2)
    pipeline.gate_action(video_id, "approve")
    drive(db, video_id, ticks=1)

    with db.tx() as conn:
        first = conn.execute(
            select(func.count()).select_from(schema.cost_events).where(
                schema.cost_events.c.video_id == video_id,
                schema.cost_events.c.kind == "image",
            )
        ).scalar_one()

    force_state(db, video_id, "render_review")
    pipeline.gate_action(video_id, "re_visualize")
    drive(db, video_id, ticks=1)

    with db.tx() as conn:
        rows = conn.execute(
            select(schema.cost_events.c.cents).where(
                schema.cost_events.c.video_id == video_id,
                schema.cost_events.c.kind == "image",
            )
        ).all()
        campaign = authz.campaign_spend_cents(conn, channel_id)
        in_use = conn.execute(
            select(func.count()).select_from(schema.shots).where(
                schema.shots.c.video_id == video_id,
                schema.shots.c.asset_id.isnot(None),
            )
        ).scalar_one()

    # Re-planning threw the first pass's shots away. The images they bought are
    # no longer part of the video, and are still part of the bill.
    assert first > 0
    assert len(rows) > in_use
    assert sum(row.cents for row in rows) == pytest.approx(
        len(rows) * estimate.IMAGE_CENTS_PER_IMAGE
    )
    assert campaign >= sum(row.cents for row in rows)


def test_the_amounts_the_workers_charge_are_unchanged():
    """Task 8 moved where spend is authorized, never what it costs."""
    from engine.briefs import estimate
    from engine.workers import visualizing, voicing

    assert estimate.VOICE_CENTS_PER_CHAR == 30.0 / 1000
    assert estimate.IMAGE_CENTS_PER_IMAGE == 5.5
    assert voicing._COST_PER_CHAR == estimate.VOICE_CENTS_PER_CHAR
    assert visualizing._REPLICATE_COST_PER_IMAGE == estimate.IMAGE_CENTS_PER_IMAGE
    assert estimate.MODEL_PRICES["claude-sonnet-4-6"] == {"in": 300.0, "out": 1500.0}
    assert estimate.WEB_SEARCH_CENTS == 1.0


def test_acknowledging_the_hold_does_not_buy_the_call_it_refused(
    started_production, paid_transports
):
    """The existing operator path clears the hold; the ceiling still refuses.

    An authorization hold has to be releasable or a production is stranded, and
    it has to survive the release or the release is a bypass. Both are asserted
    here against `budget_ops.acknowledge`, which is the surface that already
    clears `budget.*` holds.
    """
    from engine import budget_ops
    from engine import production_authorization as authz

    db, video_id, channel_id = started_production
    spend(
        db,
        channel_id=channel_id,
        video_id=video_id,
        cents=video_row(db, video_id).authorized_cost_cents,
    )
    drive(db, video_id, ticks=2)
    assert video_row(db, video_id).hold_reason == authz.AUTHORIZATION_REQUIRED

    with db.tx() as conn:
        budget_ops.acknowledge(conn, channel_id, user_id="dev-user")
    assert video_row(db, video_id).hold_reason is None

    drive(db, video_id, ticks=1)

    assert video_row(db, video_id).hold_reason == authz.AUTHORIZATION_REQUIRED
    assert [event for event in paid_transports if event[0] == "provider"] == []
