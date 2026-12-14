"""Whether a channel may spend, and how much it already has.

Read-only query layer by design — this module answers questions and returns
decisions, but never writes a row. It defines Decision and BudgetExceeded for
callers to handle; the decision logic itself never enforces.

Its two callers need different things from a denial — a CLI wants a message,
a worker wants a hold — so the decision is returned, not enforced here.

Budgets are commercial policy owned by a project, which is why the numbers live
in the database rather than in niche YAML: a member edits them in the product,
and the rule that YAML is the source of truth covers creative and pipeline
configuration, not money.
"""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import select

from engine import cost, schema

DEFAULT_MONTHLY_CENTS = 5000
DEFAULT_ITEM_CENTS = 800


def _env_cents(name: str, fallback: int) -> int:
    """Read at call time, not import time, so tests can monkeypatch the env."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return fallback
    try:
        value = int(raw)
    except ValueError:
        return fallback
    return value if value > 0 else fallback


@dataclass(frozen=True)
class Limits:
    monthly_cents: int
    item_cents: int


def resolve_limits(conn, channel_id: str) -> Limits:
    """The most specific budget that is set, else the deployment default.

    `project_streams.monthly_budget_cents` is deliberately not consulted: a
    channel maps to a project, not to a stream, so a stream budget has no
    defined relationship to this channel's spend.
    """
    c = schema.channels
    row = conn.execute(
        select(c.c.monthly_budget_cents, c.c.project_id).where(c.c.id == channel_id)
    ).one()

    monthly = row.monthly_budget_cents
    if monthly is None and row.project_id is not None:
        monthly = conn.execute(
            select(schema.projects.c.monthly_budget_cents)
            .where(schema.projects.c.id == row.project_id)
        ).scalar()
    if monthly is None:
        monthly = _env_cents("BUDGET_DEFAULT_MONTHLY_CENTS", DEFAULT_MONTHLY_CENTS)

    return Limits(
        monthly_cents=int(monthly),
        item_cents=_env_cents("BUDGET_DEFAULT_ITEM_CENTS", DEFAULT_ITEM_CENTS),
    )


def month_start(conn, channel_id: str, *, now: dt.datetime | None = None) -> dt.datetime:
    """Midnight on the 1st, in the channel's own timezone.

    A budget month that turned over at UTC midnight would reset at 5:30am for
    an operator in Kolkata, which is neither the start of their month nor a
    time they would think to look.
    """
    tz_name = conn.execute(
        select(schema.channels.c.timezone).where(schema.channels.c.id == channel_id)
    ).scalar() or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001 - a bad tz must not stop the pipeline
        tz = ZoneInfo("UTC")

    moment = (now or dt.datetime.now(dt.timezone.utc)).astimezone(tz)
    return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_to_date_cents(conn, channel_id: str, *, now: dt.datetime | None = None) -> int:
    """Spend so far this budget month, in whole cents.

    The ledger stores floats; budget comparisons are integer cents so two
    equal amounts always compare equal.
    """
    since = month_start(conn, channel_id, now=now)
    # month_start returns the local-timezone month boundary, but SQLAlchemy's
    # SQLite dialect does not normalize tz-aware datetimes to UTC before binding
    # them to queries — it formats them as naive wall-clock strings, causing the
    # comparison to fail for non-UTC channels. Convert to UTC here so the query
    # compares correctly. This matters: budgets authorize spending.
    since_utc = since.astimezone(dt.timezone.utc)
    return round(cost.channel_total(conn, channel_id, since=since_utc))


MONTHLY_EXCEEDED = "budget.monthly_exceeded"
ITEM_OVERRUN = "budget.item_overrun"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason_code: str | None
    spent_cents: int
    limit_cents: int


class BudgetExceeded(RuntimeError):
    """This channel may not start new work. Carries the numbers that refused."""

    def __init__(self, decision: Decision):
        self.decision = decision
        super().__init__(
            f"{decision.reason_code}: spent {decision.spent_cents}c "
            f"of {decision.limit_cents}c"
        )


def may_start_work(conn, channel_id: str, *, now: dt.datetime | None = None) -> Decision:
    """May this channel begin work that will cost money?

    Two ways to be denied. The month's budget is spent, or an item overran its
    ceiling and nobody has looked at it yet. The second is what keeps a defect
    from costing a week of videos instead of one: the breaching item is allowed
    to finish, but nothing new starts until a human acknowledges it.
    """
    limits = resolve_limits(conn, channel_id)
    spent = month_to_date_cents(conn, channel_id, now=now)

    if spent >= limits.monthly_cents:
        return Decision(False, MONTHLY_EXCEEDED, spent, limits.monthly_cents)

    o = schema.budget_overruns
    open_overrun = conn.execute(
        select(o.c.limit_cents, o.c.spent_cents).where(
            o.c.channel_id == channel_id,
            o.c.acknowledged_at.is_(None),
        ).limit(1)
    ).first()
    if open_overrun is not None:
        return Decision(
            False, ITEM_OVERRUN,
            int(open_overrun.spent_cents), int(open_overrun.limit_cents),
        )

    return Decision(True, None, spent, limits.monthly_cents)
