"""Budgets that already existed as columns and meant nothing."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select

from engine import budget, cost, schema
from engine.pipeline import ChannelHoldRequired


def test_budget_overruns_records_the_limit_it_tripped_on(tmp_db, channel):
    """limit_cents is captured at detection, not resolved later.

    Budgets change. An overrun row that re-read today's limit would rewrite
    its own history -- the same reason niche_config_versions is a snapshot.
    """
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id=None, kind="monthly",
            limit_cents=5000, spent_cents=5120,
        ))
        row = conn.execute(select(schema.budget_overruns)).one()

    assert row.kind == "monthly"
    assert row.limit_cents == 5000
    assert row.spent_cents == 5120
    assert row.acknowledged_at is None
    assert row.detected_at is not None


def test_an_item_overrun_is_unique_per_video(tmp_db, channel):
    """Concurrent detectors must have a database-enforced single event."""
    from sqlalchemy.exc import IntegrityError

    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="scripting", form_key="f",
        ))
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id="v1", kind="item", limit_cents=800, spent_cents=900,
        ))
        with pytest.raises(IntegrityError):
            conn.execute(schema.budget_overruns.insert().values(
                channel_id=ch_id, video_id="v1", kind="item", limit_cents=800,
                spent_cents=900,
            ))


def test_limits_prefer_the_channel_over_the_project(tmp_db, channel):
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.projects.insert().values(
            id="p1", display_name="P", platform="instagram",
            monthly_budget_cents=9000,
        ))
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(project_id="p1", monthly_budget_cents=1200))
        limits = budget.resolve_limits(conn, ch_id)

    assert limits.monthly_cents == 1200


def test_limits_fall_back_to_the_project(tmp_db, channel):
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.projects.insert().values(
            id="p1", display_name="P", platform="instagram",
            monthly_budget_cents=9000,
        ))
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(project_id="p1", monthly_budget_cents=None))
        limits = budget.resolve_limits(conn, ch_id)

    assert limits.monthly_cents == 9000


def test_a_channel_with_no_project_falls_back_to_the_default(tmp_db, channel, monkeypatch):
    """project_id is nullable -- it is a compatibility bridge, and a legacy
    channel may have none. An unresolvable budget must never silently mean
    unlimited."""
    monkeypatch.setenv("BUDGET_DEFAULT_MONTHLY_CENTS", "4200")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(project_id=None, monthly_budget_cents=None))
        limits = budget.resolve_limits(conn, ch_id)

    assert limits.monthly_cents == 4200


def test_month_boundary_uses_the_channel_timezone(tmp_db, channel):
    """A UTC month boundary rolls the budget over at the wrong moment for
    every operator who is not on UTC."""
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(timezone="Asia/Kolkata"))
        # 2026-09-01 00:30 UTC is still 2026-09-01 06:00 in Kolkata, but
        # 2026-08-31 19:00 UTC is 2026-09-01 00:30 local -- already September.
        local_new_month = dt.datetime(2026, 8, 31, 19, 0, tzinfo=dt.timezone.utc)
        start = budget.month_start(conn, ch_id, now=local_new_month)

    assert start.astimezone(dt.timezone.utc) == dt.datetime(
        2026, 8, 31, 18, 30, tzinfo=dt.timezone.utc
    )


def test_month_to_date_sums_only_this_month(tmp_db, channel):
    ch_id, _, _ = channel
    now = dt.datetime(2026, 8, 23, 12, 0, tzinfo=dt.timezone.utc)
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(timezone="UTC"))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=150.0)
        conn.execute(schema.cost_events.update().values(
            created_at=dt.datetime(2026, 7, 15, tzinfo=dt.timezone.utc)
        ))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=75.0)
        spent = budget.month_to_date_cents(conn, ch_id, now=now)

    assert spent == 75


def test_month_to_date_handles_positive_offset_timezones(tmp_db, channel):
    """Verify month-to-date works correctly with positive UTC offsets (Asia/Kolkata).

    Without UTC normalization, the tz-aware datetime gets formatted as a naive
    wall-clock string by SQLAlchemy's SQLite dialect, causing the comparison to
    be silently wrong. This test covers the case where events near the boundary
    would be silently missed (permitted overspend).

    Event created_at = 2026-08-31T20:00:00Z (UTC)
    = 2026-09-01T01:30:00 (Asia/Kolkata), which is in September locally.
    now = 2026-09-01T10:00:00Z (local month boundary already passed)
    month_start should be 2026-09-01 00:00:00+05:30 local
    month_to_date_cents should include the 150 cents because the event is in
    September locally, even though it's still August 31 in UTC.
    """
    ch_id, _, _ = channel
    now = dt.datetime(2026, 9, 1, 10, 0, tzinfo=dt.timezone.utc)
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(timezone="Asia/Kolkata"))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=150.0)
        conn.execute(schema.cost_events.update().values(
            created_at=dt.datetime(2026, 8, 31, 20, 0, tzinfo=dt.timezone.utc)
        ))
        spent = budget.month_to_date_cents(conn, ch_id, now=now)

    assert spent == 150


def test_month_to_date_handles_negative_offset_timezones(tmp_db, channel):
    """Verify month-to-date works correctly with negative UTC offsets (America/New_York).

    Without UTC normalization, the tz-aware datetime gets formatted as a naive
    wall-clock string by SQLAlchemy's SQLite dialect, causing the comparison to
    be silently wrong. This test covers the case where events are incorrectly
    included (denies legitimate work).

    Event created_at = 2026-09-01T02:00:00Z (UTC)
    = 2026-08-31T22:00:00 (America/New_York), which is still August locally.
    now = 2026-09-01T12:00:00Z (local month is September)
    month_start should be 2026-09-01 00:00:00-04:00 local
    month_to_date_cents should NOT include the 150 cents because the event is
    in August locally, even though it's already September 1 in UTC.
    """
    ch_id, _, _ = channel
    now = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.timezone.utc)
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(timezone="America/New_York"))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=150.0)
        conn.execute(schema.cost_events.update().values(
            created_at=dt.datetime(2026, 9, 1, 2, 0, tzinfo=dt.timezone.utc)
        ))
        spent = budget.month_to_date_cents(conn, ch_id, now=now)

    assert spent == 0


def test_work_is_allowed_under_the_limit(tmp_db, channel):
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=1000))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=300.0)
        decision = budget.may_start_work(conn, ch_id)

    assert decision.allowed
    assert decision.reason_code is None


def test_work_is_denied_at_the_limit(tmp_db, channel):
    """At, not merely over: a limit that is reached is spent."""
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=1000))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=1000.0)
        decision = budget.may_start_work(conn, ch_id)

    assert not decision.allowed
    assert decision.reason_code == "budget.monthly_exceeded"
    assert decision.spent_cents == 1000
    assert decision.limit_cents == 1000


def test_an_unacknowledged_item_overrun_denies_new_work(tmp_db, channel):
    """The blast radius of a runaway item is that item, not the next ten."""
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=100000))
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id=None, kind="item",
            limit_cents=800, spent_cents=3070,
        ))
        decision = budget.may_start_work(conn, ch_id)

    assert not decision.allowed
    assert decision.reason_code == "budget.item_overrun"


def test_an_acknowledged_overrun_does_not_deny_work(tmp_db, channel):
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=100000))
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id=None, kind="item",
            limit_cents=800, spent_cents=3070,
            acknowledged_at=dt.datetime.now(dt.timezone.utc),
        ))
        decision = budget.may_start_work(conn, ch_id)

    assert decision.allowed


def test_budget_is_an_allowlisted_hold_prefix():
    """tick() already holds without burning a retry attempt; the reason code
    just has to be one it will accept."""
    hold = ChannelHoldRequired("ch1", "budget.monthly_exceeded")
    assert hold.reason_code == "budget.monthly_exceeded"

    with pytest.raises(ValueError):
        ChannelHoldRequired("ch1", "made.up.prefix")


def test_budget_exceeded_exception_round_trips():
    """BudgetExceeded carries the decision that refused it."""
    decision = budget.Decision(
        allowed=False,
        reason_code="budget.monthly_exceeded",
        spent_cents=5000,
        limit_cents=5000,
    )
    exc = budget.BudgetExceeded(decision)

    assert exc.decision is decision
    assert "5000c" in str(exc)
    assert "budget.monthly_exceeded" in str(exc)


def test_monthly_budget_denial_takes_precedence_over_item_overrun(tmp_db, channel):
    """When both conditions exist, monthly_exceeded is checked first and returned.

    This pins the denial precedence as a contract. If someone reorders the
    checks or decides item-overrun should take priority, this test breaks.
    """
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=1000))
        # Record spend at the limit
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=1000.0)
        # Also create an unacknowledged item overrun
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id=None, kind="item",
            limit_cents=800, spent_cents=3070,
        ))
        decision = budget.may_start_work(conn, ch_id)

    # Both conditions trigger, but monthly_exceeded wins because it's checked first
    assert not decision.allowed
    assert decision.reason_code == "budget.monthly_exceeded"
    assert decision.spent_cents == 1000
    assert decision.limit_cents == 1000


def test_item_overrun_does_not_affect_other_channels(tmp_db, channel):
    """An unacknowledged overrun on channel A does not prevent work on channel B.

    This ensures the WHERE clause filtering by channel_id is correct.
    One channel's overrun must not halt every channel.
    """
    from engine import niche as niche_mod

    ch1_id, _, _ = channel
    cfg = niche_mod.load("history-animation")

    # Create a second channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch2", display_name="Test 2", niche_key=cfg.key, platform_accounts={},
            status="ready",
        ))
        # Set generous budgets on both
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch1_id)
                     .values(monthly_budget_cents=100000))
        conn.execute(schema.channels.update().where(schema.channels.c.id == "ch2")
                     .values(monthly_budget_cents=100000))
        # Create an unacknowledged overrun on ch1 only
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch1_id, video_id=None, kind="item",
            limit_cents=800, spent_cents=3070,
        ))
        # ch1 should be blocked
        decision_ch1 = budget.may_start_work(conn, ch1_id)
        # ch2 should be allowed
        decision_ch2 = budget.may_start_work(conn, "ch2")

    assert not decision_ch1.allowed
    assert decision_ch1.reason_code == "budget.item_overrun"
    assert decision_ch2.allowed
    assert decision_ch2.reason_code is None


def test_a_channel_over_budget_cannot_propose_a_batch(tmp_db, channel, fake_llm):
    """The refusal has to land before the LLM call, or the check costs money
    to perform."""
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=500))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=500.0)

    with pytest.raises(budget.BudgetExceeded) as exc:
        topics_worker.propose_batch(ch_id, n=3)

    assert exc.value.decision.reason_code == "budget.monthly_exceeded"
    assert fake_llm.calls == [], "spent money deciding it could not spend money"


def test_gate1_approval_is_refused_over_budget(tmp_db, channel, fake_llm):
    """Approving a topic is the moment it becomes a ~$3 video."""
    from engine import pipeline
    from engine.states import State
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    with tmp_db.tx() as conn:
        vid = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=100))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=100.0)

    with pytest.raises(budget.BudgetExceeded):
        pipeline.gate_action(vid, "approve")

    with tmp_db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == vid)
        ).scalar_one()
    assert state == State.TOPIC_PROPOSED.value, "state changed despite refusal"


def test_gate2_approval_is_unaffected_by_budget(tmp_db, channel, fake_llm):
    """An in-flight video is never stranded. Only new work is gated."""
    from engine import pipeline
    from engine.states import State
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    with tmp_db.tx() as conn:
        vid = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="A script.",
            word_count=2, est_duration_s=2.0,
        ))
        conn.execute(schema.videos.update().where(schema.videos.c.id == vid)
                     .values(state=State.SCRIPT_REVIEW.value))
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=1))
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=500.0)

    assert pipeline.gate_action(vid, "approve") == State.SCRIPT_APPROVED


# --------------------------------------------------------------------------
# Item overrun detection: cost.record() observes, never prevents
# --------------------------------------------------------------------------


def test_an_item_over_its_ceiling_writes_one_overrun(tmp_db, channel, monkeypatch):
    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "200")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="scripting", form_key="f",
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="script",
                    provider="anthropic", cents=150.0)
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="factcheck",
                    provider="anthropic", cents=120.0)
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="voice",
                    provider="elevenlabs", cents=30.0)
        rows = conn.execute(select(schema.budget_overruns)).all()

    assert len(rows) == 1, "a second breach must not write a second row"
    assert rows[0].video_id == "v1"
    assert rows[0].kind == "item"
    assert rows[0].limit_cents == 200
    assert rows[0].spent_cents == 270


def test_detection_never_aborts_the_spending_transaction(tmp_db, channel, monkeypatch):
    """The artifact the money just bought must still commit.

    Raising here would roll back the asset row while the provider keeps the
    payment -- spend with nothing to show for it.
    """
    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "10")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="voicing", form_key="f",
        ))
        conn.execute(schema.assets.insert().values(
            video_id="v1", kind="voice", uri="s3://b/v.mp3", provider="elevenlabs",
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="voice",
                    provider="elevenlabs", cents=900.0)

    with tmp_db.tx() as conn:
        asset = conn.execute(
            select(schema.assets.c.id).where(schema.assets.c.video_id == "v1")
        ).first()
    assert asset is not None, "the artifact was rolled back by its own detector"


def test_detection_failure_does_not_abort_the_spending_transaction(
    tmp_db, channel, monkeypatch
):
    """The scenario the try/except exists for: resolve_limits itself blows up.

    A vanished channel row (or any other SQLAlchemyError inside detection)
    must not take the artifact the money just bought down with it.
    """
    from sqlalchemy.exc import NoResultFound

    def _boom(conn, channel_id):
        raise NoResultFound("channel row vanished")

    monkeypatch.setattr(budget, "resolve_limits", _boom)
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="voicing", form_key="f",
        ))
        conn.execute(schema.assets.insert().values(
            video_id="v1", kind="voice", uri="s3://b/v.mp3", provider="elevenlabs",
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="voice",
                    provider="elevenlabs", cents=900.0)

    with tmp_db.tx() as conn:
        asset = conn.execute(
            select(schema.assets.c.id).where(schema.assets.c.video_id == "v1")
        ).first()
    assert asset is not None, "the artifact was rolled back by detection's own failure"


def test_acknowledging_clears_the_hold_and_stamps_the_row(tmp_db, channel):
    """Without this the channel is held forever: clear_channel_holds is called
    in exactly one place today, hard-coded to the credential prefix."""
    from engine import budget_ops

    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="scripting", form_key="f",
            hold_reason="budget.item_overrun",
        ))
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id="v1", kind="item",
            limit_cents=800, spent_cents=3070,
        ))

        count = budget_ops.acknowledge(conn, ch_id, user_id="dev-user")

        row = conn.execute(select(schema.budget_overruns)).one()
        held = conn.execute(
            select(schema.videos.c.hold_reason).where(schema.videos.c.id == "v1")
        ).scalar_one()

    assert count == 1
    assert row.acknowledged_at is not None
    assert row.acknowledged_by == "dev-user"
    assert held is None
    assert budget_ops is not None


def test_acknowledging_does_not_touch_credential_holds(tmp_db, channel):
    """Each hold class is cleared by the person who understands it."""
    from engine import budget_ops

    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="publishing", form_key="f",
            hold_reason="credential.identity_mismatch",
        ))
        budget_ops.acknowledge(conn, ch_id, user_id="dev-user")
        held = conn.execute(
            select(schema.videos.c.hold_reason).where(schema.videos.c.id == "v1")
        ).scalar_one()

    assert held == "credential.identity_mismatch"


def test_acknowledging_is_the_escape_hatch_that_lets_work_resume(tmp_db, channel):
    """The property this task exists to deliver: a channel stuck behind a budget
    hold can actually resume, exercised through the write path that ships,
    not by stamping acknowledged_at with a raw insert."""
    from engine import budget_ops

    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.update().where(schema.channels.c.id == ch_id)
                     .values(monthly_budget_cents=100000))
        conn.execute(schema.budget_overruns.insert().values(
            channel_id=ch_id, video_id=None, kind="item",
            limit_cents=800, spent_cents=3070,
        ))

        before = budget.may_start_work(conn, ch_id)
        budget_ops.acknowledge(conn, ch_id, user_id="dev-user")
        after = budget.may_start_work(conn, ch_id)

    assert before.allowed is False
    assert after.allowed is True


def test_a_video_past_its_ceiling_is_not_retried(tmp_db, channel, monkeypatch):
    """MAX_ATTEMPTS counts attempts, not money. Three fact-check attempts at
    ~90c each cost far more than three cheap ones, and the counter cannot
    tell the difference."""
    from engine import pipeline
    from engine.states import WorkClass

    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "200")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="fact_checking",
            form_key="f", attempts=2,
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="factcheck",
                    provider="anthropic", cents=270.0)

    with tmp_db.tx() as conn:
        claims = pipeline.claim(conn, limit=5, leased_by="t",
                                 work_class=WorkClass.FAST)

    assert [c.video_id for c in claims] == [], "kept retrying a video past its ceiling"

    with tmp_db.tx() as conn:
        hold = conn.execute(
            select(schema.videos.c.hold_reason).where(schema.videos.c.id == "v1")
        ).scalar_one()
    assert hold == "budget.item_overrun"


def test_over_ceiling_sweep_leaves_an_active_lease_untouched(tmp_db, channel, monkeypatch):
    """The ceiling stops retries; it must not revoke a worker already spending."""
    from engine import pipeline
    from engine.states import WorkClass

    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "200")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="fact_checking", form_key="f",
            attempts=1,
            lease_token="active-lease", leased_by="ticker-a",
            lease_expires_at=pipeline._now() + dt.timedelta(minutes=5),
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="factcheck",
                    provider="anthropic", cents=270.0)
        pipeline.claim(conn, limit=5, leased_by="ticker-b", work_class=WorkClass.FAST)
        row = conn.execute(
            select(schema.videos.c.hold_reason, schema.videos.c.lease_token)
            .where(schema.videos.c.id == "v1")
        ).one()

    assert row.hold_reason is None
    assert row.lease_token == "active-lease"


def test_over_ceiling_sweep_does_not_hold_a_first_pass(tmp_db, channel, monkeypatch):
    """The item that breached remains eligible to finish its first pass."""
    from engine import pipeline
    from engine.states import WorkClass

    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "200")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="fact_checking", form_key="f",
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="factcheck",
                    provider="anthropic", cents=270.0)
        claims = pipeline.claim(conn, limit=5, leased_by="ticker", work_class=WorkClass.FAST)

    assert [claim.video_id for claim in claims] == ["v1"]


def test_acknowledging_an_item_overrun_allows_its_retry(tmp_db, channel, monkeypatch):
    """Acknowledgement is an override, rather than a hold cleared for one tick."""
    from engine import budget_ops, pipeline
    from engine.states import WorkClass

    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "200")
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1", state="fact_checking", form_key="f",
            attempts=1,
        ))
        cost.record(conn, channel_id=ch_id, video_id="v1", kind="factcheck",
                    provider="anthropic", cents=270.0)
        pipeline.claim(conn, limit=5, leased_by="ticker", work_class=WorkClass.FAST)
        budget_ops.acknowledge(conn, ch_id, user_id="dev-user")
        claims = pipeline.claim(conn, limit=5, leased_by="ticker", work_class=WorkClass.FAST)

    assert [claim.video_id for claim in claims] == ["v1"]
