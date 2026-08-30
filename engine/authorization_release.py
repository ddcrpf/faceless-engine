"""Authorize more money for one production, and actually let it continue.

A held production is usually held by one of two independent ceilings, and
raising only the one a person happens to be looking at is the failure this
module exists to prevent. `authorize_stage` compares the projected spend
against the creator's captured maximum and, separately, against the
single-video anomaly pause. A video the pause stopped will be stopped again on
the very next tick unless the pause is lifted for that video too.

So one decision moves both: the captured maximum becomes the new figure, and
the anomaly pause for this video is released to the same figure. Nothing else
moves. The remaining experiment authorization, the project's monthly budget,
and the operational per-video limit are different decisions with different
scopes, and a video held by one of those stays held.

This is a spending decision, so it is made the way the start operation is made:
compare-and-set against the value the operator was actually looking at, refused
if it has moved, and written to the append-only audit log with the actor and
both figures.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select

from engine import audit, budget, schema
from engine import production_authorization as authz

__all__ = [
    "AuthorizationNotFound",
    "AuthorizationRefused",
    "AuthorizationStale",
    "adjust_authorization",
    "authorization_state",
]

#: Holds this decision is allowed to clear. Every other hold -- an exhausted
#: campaign, a monthly budget, an unacknowledged overrun, a credential problem
#: -- is a different decision by a different person about a different scope.
RELEASABLE_HOLDS = (authz.AUTHORIZATION_REQUIRED, authz.ANOMALY_PAUSE)

_HOLD_KINDS = {
    authz.AUTHORIZATION_REQUIRED: "maximum_reached",
    authz.ANOMALY_PAUSE: "single_video_pause",
}


class AuthorizationNotFound(RuntimeError):
    """No production here that this member may see."""


class AuthorizationStale(RuntimeError):
    """The maximum moved since it was read. Carries the value that won."""

    def __init__(self, current_cents: int | None):
        self.current_cents = current_cents
        super().__init__("authorization changed elsewhere")


class AuthorizationRefused(RuntimeError):
    """A figure this decision may not set."""


def _production_or_404(conn, *, actor_id: str, video_id: str):
    """Membership-scoped, so a non-member cannot learn the production exists."""
    row = conn.execute(
        select(
            schema.videos.c.id,
            schema.videos.c.channel_id,
            schema.videos.c.authorized_cost_cents,
            schema.videos.c.anomaly_pause_released_cents,
            schema.videos.c.hold_reason,
            schema.channels.c.project_id,
        )
        .select_from(
            schema.videos.join(
                schema.channels, schema.channels.c.id == schema.videos.c.channel_id
            ).join(
                schema.project_members,
                schema.project_members.c.project_id == schema.channels.c.project_id,
            )
        )
        .where(
            schema.videos.c.id == video_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if row is None:
        raise AuthorizationNotFound("production is unavailable")
    return row


def authorization_state(row) -> dict[str, Any]:
    """What a creator surface may say about this production's spending hold.

    The internal reason code never crosses this boundary; the two holds a
    person can act on here are named in product terms, and every other hold is
    simply not this control's business.
    """
    kind = _HOLD_KINDS.get(row.hold_reason or "")
    return {
        "maximum_cents": row.authorized_cost_cents,
        "held": kind is not None,
        "hold_kind": kind,
    }


def adjust_authorization(
    conn,
    *,
    actor_id: str,
    video_id: str,
    current_maximum_cents: int | None,
    new_maximum_cents: int,
) -> dict[str, Any]:
    """Raise this production's maximum and lift the anomaly pause with it."""
    row = _production_or_404(conn, actor_id=actor_id, video_id=video_id)
    if row.authorized_cost_cents != current_maximum_cents:
        raise AuthorizationStale(row.authorized_cost_cents)
    if new_maximum_cents <= (row.authorized_cost_cents or 0):
        raise AuthorizationRefused("a new maximum must be higher than the current one")

    now = dt.datetime.now(dt.timezone.utc)
    videos = schema.videos
    guard = (
        videos.c.authorized_cost_cents.is_(None)
        if current_maximum_cents is None
        else videos.c.authorized_cost_cents == current_maximum_cents
    )
    changed = conn.execute(
        videos.update()
        .where(videos.c.id == video_id, guard)
        .values(
            authorized_cost_cents=new_maximum_cents,
            # Both ceilings, in one statement, so no tick can observe a video
            # whose maximum was raised while the pause still holds it.
            anomaly_pause_released_cents=new_maximum_cents,
            updated_at=now,
        )
    )
    if changed.rowcount != 1:
        raise AuthorizationStale(row.authorized_cost_cents)

    hold_cleared = bool(
        conn.execute(
            videos.update()
            .where(videos.c.id == video_id, videos.c.hold_reason.in_(RELEASABLE_HOLDS))
            .values(hold_reason=None, held_at=None, updated_at=now)
        ).rowcount
    )

    audit.write_audit_event(
        conn,
        actor_user_id=actor_id,
        project_id=row.project_id,
        kind="production.authorization_adjusted",
        target_type="video",
        target_id=video_id,
        detail={
            "previous_maximum_cents": row.authorized_cost_cents,
            "new_maximum_cents": new_maximum_cents,
            "single_video_pause_released_cents": new_maximum_cents,
            "released_hold": row.hold_reason if hold_cleared else None,
        },
    )

    item_limit = budget.resolve_limits(conn, row.channel_id).item_cents
    return {
        "maximum_cents": new_maximum_cents,
        "previous_maximum_cents": row.authorized_cost_cents,
        "single_video_pause_released": True,
        "hold_cleared": hold_cleared,
        # Stated rather than raised: the project's per-video operational limit
        # is a different decision, and if it is the lower figure it is what
        # this production will now stop against.
        "project_item_limit_cents": int(item_limit),
        "above_project_item_limit": new_maximum_cents > int(item_limit),
    }
