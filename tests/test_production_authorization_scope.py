"""Scope the owned-channel experiment without changing legacy productions."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.brief_production_helpers import spend

pytest_plugins = (
    "tests.brief_start_fixtures",
    "tests.brief_production_fixtures",
)


def _legacy_video(db, channel_id: str, *, authorized_cost_cents: int | None = None) -> str:
    from engine import schema

    topic_id = "legacy-topic"
    video_id = "legacy-video"
    with db.tx() as conn:
        conn.execute(
            schema.topics.insert().values(
                id=topic_id,
                channel_id=channel_id,
                batch_id="legacy-batch",
                title="Legacy topic",
                angle="Existing production path",
                form_key="chronological",
            )
        )
        conn.execute(
            schema.videos.insert().values(
                id=video_id,
                channel_id=channel_id,
                topic_id=topic_id,
                state="script_review",
                form_key="chronological",
                production_draft_id=None,
                authorized_cost_cents=authorized_cost_cents,
            )
        )
    return video_id


def test_internal_campaign_ignores_spend_from_legacy_videos(started_production):
    """Removing the experiment filter must make this fail at the campaign cap."""
    from engine import production_authorization as authz

    db, experiment_video_id, channel_id = started_production
    legacy_video_id = _legacy_video(db, channel_id)
    spend(
        db,
        channel_id=channel_id,
        video_id=legacy_video_id,
        cents=authz.campaign_authorization_cents(),
    )

    with db.tx() as conn:
        assert authz.campaign_spend_cents(conn, channel_id) == pytest.approx(0.0)
        authz.authorize_stage(
            conn,
            experiment_video_id,
            stage="script",
            high_incremental_cents=1.0,
        )


def test_internal_campaign_limits_do_not_apply_to_legacy_videos(started_production):
    """Applying the experiment branch globally must make this fail at ₹750."""
    from engine import production_authorization as authz

    db, _, channel_id = started_production
    legacy_video_id = _legacy_video(db, channel_id)
    spend(
        db,
        channel_id=channel_id,
        video_id=legacy_video_id,
        cents=authz.single_video_anomaly_cents(),
    )

    with db.tx() as conn:
        authz.authorize_stage(
            conn,
            legacy_video_id,
            stage="script",
            high_incremental_cents=1.0,
        )


def test_internal_campaign_budget_does_not_reset_each_project_budget_month(
    started_production,
):
    """Adding a monthly cutoff to experiment spend must make this fail."""
    from engine import production_authorization as authz
    from engine import schema

    db, experiment_video_id, channel_id = started_production
    spend(db, channel_id=channel_id, video_id=experiment_video_id, cents=27.0)
    with db.tx() as conn:
        conn.execute(
            schema.cost_events.update()
            .where(schema.cost_events.c.video_id == experiment_video_id)
            .values(created_at=dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc))
        )
        assert authz.campaign_spend_cents(conn, channel_id) == pytest.approx(27.0)


def test_null_legacy_authorization_is_not_an_implicit_item_authorization(
    started_production, monkeypatch
):
    """Falling back to the item limit before a call must make this fail."""
    from engine import production_authorization as authz

    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "800")
    db, _, channel_id = started_production
    legacy_video_id = _legacy_video(db, channel_id)
    spend(db, channel_id=channel_id, video_id=legacy_video_id, cents=799.0)

    with db.tx() as conn:
        authz.authorize_stage(
            conn,
            legacy_video_id,
            stage="script",
            high_incremental_cents=2.0,
        )


def test_explicit_legacy_authorization_is_still_enforced(started_production):
    from engine import production_authorization as authz

    db, _, channel_id = started_production
    legacy_video_id = _legacy_video(db, channel_id, authorized_cost_cents=100)
    spend(db, channel_id=channel_id, video_id=legacy_video_id, cents=100.0)

    with db.tx() as conn, pytest.raises(
        authz.AuthorizationIncreaseRequired
    ) as caught:
        authz.authorize_stage(
            conn,
            legacy_video_id,
            stage="script",
            high_incremental_cents=1.0,
        )
    assert caught.value.channel_id == channel_id
    assert caught.value.reason_code == authz.AUTHORIZATION_REQUIRED
