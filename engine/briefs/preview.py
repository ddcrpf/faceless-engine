"""Cost preview for a draft, computed and stored without spending anything.

A preview is the number a creator authorizes a maximum against, so two
properties matter more than precision:

  * it costs nothing to produce. No completion, no HTTP, no storage, no
    credential transport. Only database reads and arithmetic.
  * it goes stale honestly. Everything that could move the number is hashed
    into a fingerprint, and a stored preview is judged fresh by comparing
    fingerprints rather than by age or by deleting what came before.

Superseded previews are kept. A production start points at the preview that
authorized it, so deleting an older fingerprint would erase the evidence for a
production that is already running.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from engine import budget as budget_mod
from engine import profiles, schema
from engine.briefs.estimate import (
    DEFAULT_PRICING,
    Pricing,
    StageEstimate,
    estimate_stage_bounds,
    summarise_assumptions,
)
from engine.briefs.service import DraftNotFound
from engine.briefs.validation import BriefProblem
from engine.credentials import project_connection_summaries

__all__ = [
    "DraftPreview",
    "compute_fingerprint",
    "fingerprint_inputs",
    "is_fresh",
    "preview_draft",
]

#: The provider ledger is denominated in US cents, so an estimate built from it
#: is too. Stated on the record rather than assumed by the reader.
CURRENCY = "USD"


@dataclass(frozen=True)
class DraftPreview:
    low_cents: int
    likely_cents: int
    high_cents: int
    stages: list[StageEstimate]
    assumptions: dict[str, Any]
    unpriced_stages: list[str]
    currency: str
    created_at: str
    fingerprint: str
    budget_snapshot: dict[str, Any]
    problems: list[BriefProblem] = field(default_factory=list)

    @property
    def authorizable(self) -> bool:
        """Whether this estimate can support a maximum-cost authorization.

        An unpriced paid stage cannot: the product does not ask a creator to
        approve spend nobody can bound. Every other start condition is decided
        by `validate_draft`, not here.
        """
        return not self.unpriced_stages

    def as_validation_payload(self, *, fresh: bool = True) -> dict[str, Any]:
        """The shape `briefs.validation` reads when deciding a start."""
        return {
            "fresh": fresh,
            "low_cents": self.low_cents,
            "likely_cents": self.likely_cents,
            "high_cents": self.high_cents,
            "unpriced_stages": list(self.unpriced_stages),
            "currency": self.currency,
            "fingerprint": self.fingerprint,
        }


# --------------------------------------------------------------------------
# Reading the freshness inputs
# --------------------------------------------------------------------------


def _draft_or_404(conn, *, actor_id: str, draft_id: str):
    """Membership-scoped lookup.

    A non-member gets the same answer as a missing draft, so a failed
    authorization cannot confirm that another project's draft exists.
    """
    row = conn.execute(
        select(schema.production_drafts)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.production_drafts.c.project_id,
        )
        .where(
            schema.production_drafts.c.id == draft_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if row is None:
        raise DraftNotFound("draft is unavailable")
    return row


def _references_summary(conn, draft_id: str) -> list[dict[str, Any]]:
    """Rights-relevant facts only.

    Storage URIs and display names are not fingerprint inputs: renaming a
    reference does not change what a production will cost or whether it may
    publish, and including them would make previews stale for no reason.
    """
    rows = conn.execute(
        select(
            schema.production_draft_references.c.id,
            schema.production_draft_references.c.source_kind,
            schema.production_draft_references.c.intended_use,
            schema.production_draft_references.c.rights_status,
            schema.production_draft_references.c.restrictions,
        )
        .where(schema.production_draft_references.c.draft_id == draft_id)
        .order_by(schema.production_draft_references.c.id)
    ).all()
    return [
        {
            "id": row.id,
            "source_kind": row.source_kind,
            "intended_use": row.intended_use,
            "rights_status": row.rights_status,
            "restrictions": row.restrictions,
        }
        for row in rows
    ]


def _channel_id(conn, project_id: str) -> str | None:
    return conn.execute(
        select(schema.channels.c.id).where(schema.channels.c.project_id == project_id)
    ).scalar_one_or_none()


def _budget_snapshot(conn, project_id: str) -> dict[str, Any]:
    """Current limits and month-to-date spend.

    An estimate never reserves budget; this is the state the preview was built
    against, re-checked for real when production starts.
    """
    channel_id = _channel_id(conn, project_id)
    if channel_id is None:
        return {"channel": False}
    limits = budget_mod.resolve_limits(conn, channel_id)
    spent = budget_mod.month_to_date_cents(conn, channel_id)
    return {
        "channel": True,
        "monthly_limit_cents": int(limits.monthly_cents),
        "item_limit_cents": int(limits.item_cents),
        "spent_month_to_date_cents": int(spent),
        "remaining_cents": max(0, int(limits.monthly_cents) - int(spent)),
    }


def _connection_verified_at(conn, project_id: str) -> str | None:
    summary = project_connection_summaries(conn, [project_id]).get(project_id)
    if not summary:
        return None
    return summary.get("verified_at")


def _selected_options(row) -> dict[str, Any]:
    """The creator's choices that drive production, and nothing else."""
    return {
        "stream_key": row.stream_key,
        "brief": row.brief or {},
        "profile_override": row.profile_override or {},
        "approval_override": row.approval_override or {},
        "max_authorized_cost_cents": row.max_authorized_cost_cents,
    }


def fingerprint_inputs(conn, *, actor_id: str, draft_id: str) -> dict[str, Any]:
    """Every input the specification requires a preview's freshness to track."""
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    config = profiles.resolve_for_project(
        conn, row.project_id, stream_key=row.stream_key
    )
    return {
        "draft_revision": row.revision,
        "effective_config_hash": getattr(config, "content_hash", None),
        "selected_options": _selected_options(row),
        "references": _references_summary(conn, draft_id),
        "pricing_version": DEFAULT_PRICING.version,
        "connection_verified_at": _connection_verified_at(conn, row.project_id),
        "budget_snapshot": _budget_snapshot(conn, row.project_id),
    }


def compute_fingerprint(inputs: Mapping[str, Any]) -> str:
    """Stable hash of the freshness inputs.

    Key order and whitespace cannot change it; any value can.
    """
    blob = json.dumps(inputs, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def is_fresh(conn, *, actor_id: str, draft_id: str, fingerprint: str) -> bool:
    """Whether a stored fingerprint still describes the draft as it is now.

    Comparison, never deletion: the superseded preview stays on the record.
    """
    current = compute_fingerprint(
        fingerprint_inputs(conn, actor_id=actor_id, draft_id=draft_id)
    )
    return current == fingerprint


# --------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------


def _unpriced_problem(stages: Sequence[str]) -> BriefProblem:
    return BriefProblem(
        code="cost.unpriced_stage",
        field="preview",
        message="All paid production stages need a price.",
        recovery="Adjust cost",
    )


def _persist(conn, *, draft_id: str, revision: int, preview: DraftPreview) -> None:
    """Store this fingerprint, leaving every earlier one in place.

    A repeated preview of unchanged inputs is the same fingerprint, so the
    unique constraint absorbs it rather than growing a duplicate row.
    """
    existing = conn.execute(
        select(schema.draft_cost_previews.c.id).where(
            schema.draft_cost_previews.c.draft_id == draft_id,
            schema.draft_cost_previews.c.fingerprint == preview.fingerprint,
        )
    ).first()
    if existing is not None:
        return
    values = {
        "id": str(uuid.uuid4()),
        "draft_id": draft_id,
        "draft_revision": revision,
        "fingerprint": preview.fingerprint,
        "low_cents": preview.low_cents,
        "likely_cents": preview.likely_cents,
        "high_cents": preview.high_cents,
        "stage_breakdown": [
            {
                "key": stage.key,
                "label": stage.label,
                "low_cents": stage.low_cents,
                "likely_cents": stage.likely_cents,
                "high_cents": stage.high_cents,
                "units": stage.units,
                "unit": stage.unit,
                "priced": stage.priced,
                "assumptions": stage.assumptions,
            }
            for stage in preview.stages
        ],
        "assumptions": preview.assumptions,
        "unpriced_stages": preview.unpriced_stages,
        "currency": preview.currency,
        "budget_snapshot": preview.budget_snapshot,
    }
    try:
        conn.execute(schema.draft_cost_previews.insert().values(**values))
    except IntegrityError:
        # Another writer stored the same fingerprint first. Identical inputs
        # produce an identical preview, so there is nothing to reconcile.
        pass


def preview_draft(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    pricing: Pricing = DEFAULT_PRICING,
    now: dt.datetime | None = None,
) -> DraftPreview:
    """Estimate what this draft would cost to produce, and record the estimate.

    Read-only with respect to every paid seam. The only write is the preview
    row itself.
    """
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    config = profiles.resolve_for_project(
        conn, row.project_id, stream_key=row.stream_key
    )
    brief = row.brief or {}

    stages = estimate_stage_bounds(config, brief, pricing=pricing)
    unpriced = [stage.key for stage in stages if not stage.priced]
    problems = [_unpriced_problem(unpriced)] if unpriced else []

    inputs = {
        "draft_revision": row.revision,
        "effective_config_hash": getattr(config, "content_hash", None),
        "selected_options": _selected_options(row),
        "references": _references_summary(conn, draft_id),
        "pricing_version": pricing.version,
        "connection_verified_at": _connection_verified_at(conn, row.project_id),
        "budget_snapshot": _budget_snapshot(conn, row.project_id),
    }
    moment = now or dt.datetime.now(dt.timezone.utc)

    preview = DraftPreview(
        low_cents=sum(stage.low_cents for stage in stages),
        likely_cents=sum(stage.likely_cents for stage in stages),
        high_cents=sum(stage.high_cents for stage in stages),
        stages=stages,
        assumptions=summarise_assumptions(config, brief),
        unpriced_stages=unpriced,
        currency=CURRENCY,
        created_at=moment.isoformat(),
        fingerprint=compute_fingerprint(inputs),
        budget_snapshot=inputs["budget_snapshot"],
        problems=problems,
    )
    _persist(conn, draft_id=draft_id, revision=row.revision, preview=preview)
    return preview
