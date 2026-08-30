"""May this production spend this money, right now, on this call?

Asked immediately before every paid provider call -- including before every
retry, revision, revoice, and revisualization -- because a check at the entry
to a stage authorizes the first call and nothing after it.

For a production started from the internal validation brief, the answer compares
what the video has already incurred, plus anything this attempt has committed
but not yet recorded, plus the highest the stage's next call can bill, against
three separate ceilings:

1. the maximum the creator captured when they started the production;
2. the single-video anomaly pause, which stops one runaway item even when the
   creator authorized more than it; and
3. what remains of the internal experiment authorization.

Legacy productions keep their existing operational budget behavior. They still
receive enforced provider-unit ceilings, unpriced-stage refusal, monthly-budget
checks, and open-overrun checks, but a null creator authorization is not silently
reinterpreted as one and the temporary INR experiment limits do not apply.

A refusal is a hold. It never calls the provider, and it never consumes another
retry: `pipeline.hold_claim` returns the attempt it took to get here, so an
item that is waiting for authorization is not also marching toward FAILED.

Money is recorded in the currency the providers charge in. The two rupee
ceilings are converted through one explicit, dated basis at comparison time and
never written back onto a ledger row, so a later rate does not rewrite what was
already spent.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import func, select

from engine import budget, cost, schema
from engine.db import tx
from engine.pipeline import ChannelHoldRequired
from engine.production_units import ConfigOutOfRange, UnitCeilingExceeded

__all__ = [
    "ANOMALY_PAUSE",
    "anomaly_ceiling_cents",
    "AUTHORIZATION_REQUIRED",
    "CAMPAIGN_AUTHORIZATION_INR",
    "CAMPAIGN_EXHAUSTED",
    "CONVERSION_BASIS",
    "ConversionBasis",
    "SINGLE_VIDEO_ANOMALY_INR",
    "STAGE_UNPRICED",
    "UNIT_CEILING",
    "AuthorizationHold",
    "AuthorizationIncreaseRequired",
    "StageNotPriced",
    "UnitCeilingHold",
    "authorize",
    "authorize_stage",
    "enforcing",
    "campaign_authorization_cents",
    "campaign_spend_cents",
    "inr_to_cents",
    "single_video_anomaly_cents",
    "video_ceiling_cents",
]


@dataclass(frozen=True)
class ConversionBasis:
    """One dated rate, named so a comparison can be reproduced later.

    It converts a policy ceiling written in rupees into the cents the ledger
    counts in. It is never applied to a stored amount: a cost event keeps the
    figure the provider charged, forever.
    """

    identifier: str
    inr_per_usd: float
    as_of: str


#: Recorded by hand from a published reference rate on the stated date. A newer
#: rate is a new basis with a new identifier, not an edit to this one.
CONVERSION_BASIS = ConversionBasis(
    identifier="manual-reference-2026-08-29",
    inr_per_usd=88.0,
    as_of="2026-08-29",
)

#: One video that has spent this much is anomalous, not merely expensive. It
#: pauses for a person whatever the creator authorized.
SINGLE_VIDEO_ANOMALY_INR = 750

#: The whole authorization for the internal owned-channel experiment.
CAMPAIGN_AUTHORIZATION_INR = 3_000


AUTHORIZATION_REQUIRED = "budget.authorization_required"
ANOMALY_PAUSE = "budget.single_video_anomaly"
CAMPAIGN_EXHAUSTED = "budget.campaign_exhausted"
STAGE_UNPRICED = "budget.stage_unpriced"
UNIT_CEILING = "budget.unit_ceiling"


class AuthorizationHold(ChannelHoldRequired):
    """This call may not be made. Carries the numbers that refused it."""

    def __init__(
        self,
        channel_id: str,
        reason_code: str,
        *,
        stage: str,
        projected_cents: float = 0.0,
        ceiling_cents: float = 0.0,
    ):
        self.stage = stage
        self.projected_cents = projected_cents
        self.ceiling_cents = ceiling_cents
        super().__init__(channel_id, reason_code)


class AuthorizationIncreaseRequired(AuthorizationHold):
    """Spending more on this stage needs a person to authorize more money."""


class StageNotPriced(AuthorizationHold):
    """Nothing bounds what this stage may spend, so it may not spend anything."""


class UnitCeilingHold(AuthorizationHold):
    """Work asked for more of an enforced unit than this production may buy."""


def inr_to_cents(amount_inr: float, basis: ConversionBasis | None = None) -> int:
    """Rupees as the cents the ledger counts in, under one stated basis."""
    basis = basis or CONVERSION_BASIS
    return int(round(amount_inr / basis.inr_per_usd * 100))


def single_video_anomaly_cents() -> int:
    return inr_to_cents(SINGLE_VIDEO_ANOMALY_INR)


def anomaly_ceiling_cents(released_cents: int | None) -> int:
    """The anomaly pause for one video, after any explicit release of it.

    The pause is deliberately independent of the creator's captured maximum, so
    it can stop one runaway item that was authorized generously. That
    independence is also why raising the maximum cannot move it: only a
    recorded decision about this video does, and this is where that decision is
    read.
    """
    pause = single_video_anomaly_cents()
    if released_cents is None:
        return pause
    return max(pause, int(released_cents))


def campaign_authorization_cents() -> int:
    return inr_to_cents(CAMPAIGN_AUTHORIZATION_INR)


def campaign_spend_cents(conn, channel_id: str) -> float:
    """All internal brief-production spend for this channel.

    Read straight from the ledger, so a generation that billed and then failed
    to parse, and an image that was bought and later discarded, both count. The
    provider charged for them. Legacy and unrelated channel work is excluded:
    ₹3,000 is the owned-channel experiment authorization, not a project budget.
    """
    events = schema.cost_events
    videos = schema.videos
    return float(
        conn.execute(
            select(func.coalesce(func.sum(events.c.cents), 0.0))
            .select_from(events.join(videos, events.c.video_id == videos.c.id))
            .where(
                videos.c.channel_id == channel_id,
                videos.c.production_draft_id.is_not(None),
            )
        ).scalar_one()
    )


def video_ceiling_cents(
    conn, *, channel_id: str, captured_cents: int | None
) -> int | None:
    """The creator ceiling constrained by the operational item limit, if set."""
    if captured_cents is None:
        return None
    return min(int(captured_cents), budget.resolve_limits(conn, channel_id).item_cents)


def authorize_stage(
    conn,
    video_id: str,
    *,
    stage: str,
    high_incremental_cents: float | None,
    committed_cents: float = 0.0,
) -> None:
    """Raise unless this stage's next paid call fits inside every ceiling.

    `high_incremental_cents` is the most that call can bill, derived from the
    unit the workers enforce. `None` means the stage has no enforced ceiling at
    all, which is refused outright rather than treated as free.

    `committed_cents` is spend this attempt has already committed but not yet
    written to the ledger.
    """
    row = conn.execute(
        select(
            schema.videos.c.channel_id,
            schema.videos.c.authorized_cost_cents,
            schema.videos.c.anomaly_pause_released_cents,
            schema.videos.c.production_draft_id,
        ).where(schema.videos.c.id == video_id)
    ).one()
    channel_id = row.channel_id

    if high_incremental_cents is None:
        raise StageNotPriced(channel_id, STAGE_UNPRICED, stage=stage)

    incurred = cost.video_total(conn, video_id)
    projected_item = incurred + committed_cents + high_incremental_cents

    ceiling = video_ceiling_cents(
        conn, channel_id=channel_id, captured_cents=row.authorized_cost_cents
    )
    if ceiling is not None and projected_item > ceiling:
        raise AuthorizationIncreaseRequired(
            channel_id,
            AUTHORIZATION_REQUIRED,
            stage=stage,
            projected_cents=projected_item,
            ceiling_cents=ceiling,
        )

    if row.production_draft_id is not None:
        anomaly = anomaly_ceiling_cents(row.anomaly_pause_released_cents)
        if projected_item > anomaly:
            raise AuthorizationIncreaseRequired(
                channel_id,
                ANOMALY_PAUSE,
                stage=stage,
                projected_cents=projected_item,
                ceiling_cents=anomaly,
            )

        campaign = campaign_spend_cents(conn, channel_id)
        projected_campaign = campaign + committed_cents + high_incremental_cents
        campaign_ceiling = campaign_authorization_cents()
        if projected_campaign > campaign_ceiling:
            raise AuthorizationIncreaseRequired(
                channel_id,
                CAMPAIGN_EXHAUSTED,
                stage=stage,
                projected_cents=projected_campaign,
                ceiling_cents=campaign_ceiling,
            )

    decision = budget.may_start_work(conn, channel_id)
    if not decision.allowed and decision.reason_code is not None:
        raise AuthorizationIncreaseRequired(
            channel_id,
            decision.reason_code,
            stage=stage,
            projected_cents=float(decision.spent_cents),
            ceiling_cents=float(decision.limit_cents),
        )


def authorize(
    video_id: str,
    *,
    stage: str,
    high_incremental_cents: float | None,
    committed_cents: float = 0.0,
) -> None:
    """`authorize_stage` on its own short read transaction, for worker use."""
    with tx() as conn:
        authorize_stage(
            conn,
            video_id,
            stage=stage,
            high_incremental_cents=high_incremental_cents,
            committed_cents=committed_cents,
        )


@contextmanager
def enforcing(video_id: str, *, stage: str):
    """Turn a refused unit inside this block into a safe hold."""
    try:
        yield
    except UnitCeilingExceeded as exc:
        with tx() as conn:
            raise unit_hold(conn, video_id, stage=stage, exceeded=exc) from None
    except ConfigOutOfRange as exc:
        # A configured number nobody can trust is not a licence to guess one.
        with tx() as conn:
            raise unit_hold(
                conn, video_id, stage=stage,
                exceeded=UnitCeilingExceeded(str(exc), wanted=0, ceiling=0),
            ) from None


def unit_hold(conn, video_id: str, *, stage: str, exceeded) -> UnitCeilingHold:
    """Turn a refused unit into the hold the tick loop knows how to apply."""
    channel_id = conn.execute(
        select(schema.videos.c.channel_id).where(schema.videos.c.id == video_id)
    ).scalar_one()
    return UnitCeilingHold(
        channel_id,
        UNIT_CEILING,
        stage=stage,
        projected_cents=float(exceeded.wanted),
        ceiling_cents=float(exceeded.ceiling),
    )
