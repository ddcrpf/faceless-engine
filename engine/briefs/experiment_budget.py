"""What remains of the internal owned-channel experiment authorization.

This is not the project's monthly budget and must never be readable as one.
The monthly budget is an operational limit that resets with the calendar; this
is one total authorization of ₹3,000 for the whole internal experiment, plus a
₹750 single-video pause, and neither figure resets. Every field here is named
so that a client reading the wrong key gets nothing rather than the wrong
number.

Two units appear together because two units are true. Providers bill in US
cents and the ledger keeps exactly what they charged; the two ceilings are
policy written in rupees. The conversion between them is one dated basis,
stated in the response so a figure on a screen can be reproduced later, and it
is never written back onto a ledger row.

Only spend inside the experiment counts, scoped exactly as
`production_authorization.campaign_spend_cents` scopes it: productions started
from a validation brief. Legacy and unrelated channel work is excluded.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from engine import production_authorization as authz
from engine import schema

__all__ = ["experiment_projection"]


def experiment_projection(conn, project_id: str) -> dict[str, Any]:
    """The creator-facing internal-experiment authorization for one project."""
    channel_id = conn.execute(
        select(schema.channels.c.id).where(schema.channels.c.project_id == project_id)
    ).scalar_one_or_none()

    basis = authz.CONVERSION_BASIS
    limits = {
        "total_authorization_inr": authz.CAMPAIGN_AUTHORIZATION_INR,
        "single_video_pause_inr": authz.SINGLE_VIDEO_ANOMALY_INR,
        "total_authorization_usd_cents": authz.campaign_authorization_cents(),
        "single_video_pause_usd_cents": authz.single_video_anomaly_cents(),
        "resets_monthly": False,
        "conversion_basis": {
            "identifier": basis.identifier,
            "inr_per_usd": basis.inr_per_usd,
            "as_of": basis.as_of,
        },
    }

    if channel_id is None:
        # Nothing can be produced here yet, so no spend is attributable to the
        # experiment. The flag says so rather than showing a zero that reads
        # like a full authorization.
        return {"applies": False, **limits}

    spent_cents = int(round(authz.campaign_spend_cents(conn, channel_id)))
    spent_inr = _as_inr(spent_cents, basis)
    return {
        "applies": True,
        **limits,
        "experiment_spent_usd_cents": spent_cents,
        "experiment_remaining_usd_cents": max(
            0, limits["total_authorization_usd_cents"] - spent_cents
        ),
        "experiment_spent_inr": spent_inr,
        # Subtracted in rupees rather than converted back from the cents
        # ceiling, so the rupee figure stays the policy authorization the
        # campaign was written against.
        "experiment_remaining_inr": max(
            0.0, round(authz.CAMPAIGN_AUTHORIZATION_INR - spent_inr, 2)
        ),
    }


def _as_inr(cents: int, basis: authz.ConversionBasis) -> float:
    """A ledger amount shown in rupees under the stated basis, never stored."""
    return round(cents / 100 * basis.inr_per_usd, 2)
