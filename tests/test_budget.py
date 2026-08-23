"""Budgets that already existed as columns and meant nothing."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select

from engine import budget, cost, schema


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
