"""Acknowledging a budget overrun.

Separate from `engine/budget.py` because that module is deliberately read-only.
This one writes, and the split keeps "what does the budget say" apart from
"a human has looked at it".

Raising the budget does not implicitly acknowledge. Acknowledging is the record
that somebody read why the rail fired; a budget edit that silently resumed
production would let the rail be switched off without anyone understanding it.
"""

from __future__ import annotations

import datetime as dt

from engine import schema
from engine.pipeline import clear_channel_holds


def acknowledge(conn, channel_id: str, *, user_id: str | None) -> int:
    """Clear this channel's budget holds and stamp its open overruns."""
    now = dt.datetime.now(dt.timezone.utc)
    o = schema.budget_overruns
    result = conn.execute(
        o.update()
        .where(o.c.channel_id == channel_id, o.c.acknowledged_at.is_(None))
        .values(acknowledged_at=now, acknowledged_by=user_id)
    )
    clear_channel_holds(conn, channel_id, "budget.")
    return result.rowcount
