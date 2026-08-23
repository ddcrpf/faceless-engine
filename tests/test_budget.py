"""Budgets that already existed as columns and meant nothing."""

from __future__ import annotations

from sqlalchemy import select

from engine import schema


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
