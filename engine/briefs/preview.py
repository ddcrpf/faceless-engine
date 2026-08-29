"""Cost preview for a draft, computed and stored without spending anything.

A preview is the number a creator authorizes a maximum against, so three
properties matter more than precision:

  * it costs nothing to produce. No completion, no HTTP, no storage, no
    credential transport. Only database reads and arithmetic.
  * it resolves the configuration a production start will pin, item override
    included, so the creator's own cost levers reach the estimate.
  * it goes stale honestly. Everything that could move the number or block the
    start is hashed into a fingerprint, including the full pricing content, and
    a stored preview is judged fresh by comparing against the pricing it was
    built from rather than today's.

Superseded previews are kept. A production start points at the preview that
authorized it, so deleting an older fingerprint would erase the evidence for a
production that is already running.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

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
    #: Internal. The rates and model this estimate was built from, kept for the
    #: audit record and for freshness comparison. Not creator-facing.
    pricing_snapshot: dict[str, Any] = field(default_factory=dict)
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
# Reading the state a preview depends on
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
    """Rights-relevant identity for every reference.

    Attribution and restrictions are included because they decide whether the
    material may be published, and a start that relied on a preview taken
    before they changed would be relying on the wrong rights position. Storage
    URIs are excluded: they are not rights facts and would leak into a hash
    that has no need for them.
    """
    rows = conn.execute(
        select(
            schema.production_draft_references.c.id,
            schema.production_draft_references.c.source_kind,
            schema.production_draft_references.c.display_name,
            schema.production_draft_references.c.media_type,
            schema.production_draft_references.c.intended_use,
            schema.production_draft_references.c.rights_status,
            schema.production_draft_references.c.attribution,
            schema.production_draft_references.c.restrictions,
        )
        .where(schema.production_draft_references.c.draft_id == draft_id)
        .order_by(schema.production_draft_references.c.id)
    ).all()
    return [
        {
            "id": row.id,
            "source_kind": row.source_kind,
            "display_name": row.display_name,
            "media_type": row.media_type,
            "intended_use": row.intended_use,
            "rights_status": row.rights_status,
            "attribution": row.attribution,
            "restrictions": row.restrictions,
        }
        for row in rows
    ]


def _channel_id(conn, project_id: str) -> str | None:
    return conn.execute(
        select(schema.channels.c.id).where(schema.channels.c.project_id == project_id)
    ).scalar_one_or_none()


def _budget_snapshot(conn, project_id: str) -> dict[str, Any]:
    """Limits, spend, and every condition that would refuse new paid work.

    An unacknowledged item overrun blocks a start just as firmly as an
    exhausted monthly budget, so both belong in the snapshot and in the
    fingerprint. An estimate never reserves budget; this is the state it was
    built against, re-checked for real when production starts.
    """
    channel_id = _channel_id(conn, project_id)
    if channel_id is None:
        return {"channel": False, "blocked": True, "reason_code": "channel.missing"}
    limits = budget_mod.resolve_limits(conn, channel_id)
    spent = int(budget_mod.month_to_date_cents(conn, channel_id))
    decision = budget_mod.may_start_work(conn, channel_id)
    open_overruns = conn.execute(
        select(schema.budget_overruns.c.id)
        .where(
            schema.budget_overruns.c.channel_id == channel_id,
            schema.budget_overruns.c.acknowledged_at.is_(None),
        )
        .order_by(schema.budget_overruns.c.id)
    ).scalars().all()
    return {
        "channel": True,
        "monthly_limit_cents": int(limits.monthly_cents),
        "item_limit_cents": int(limits.item_cents),
        "spent_month_to_date_cents": spent,
        "remaining_cents": max(0, int(limits.monthly_cents) - spent),
        "blocked": not decision.allowed,
        "reason_code": decision.reason_code,
        "open_overrun_ids": [int(value) for value in open_overruns],
    }


def _connection_snapshot(conn, project_id: str, stream_key: str | None) -> dict[str, Any]:
    """Safe identity and health for the destination this draft publishes to.

    Destination-matched: a connected Instagram account does not make a YouTube
    short startable, so a snapshot that ignored the stream's platform would
    call a preview fresh across a change that actually blocks the start.
    Identity and health only -- never ciphertext, tokens, or scope secrets.
    """
    platform = None
    if stream_key:
        for candidate, keys in schema.STREAM_KEYS_BY_PLATFORM.items():
            if stream_key in keys:
                platform = candidate
                break

    channel_id = _channel_id(conn, project_id)
    if channel_id is None:
        return {"platform": platform, "connected": False}

    row = conn.execute(
        select(
            schema.channel_credentials.c.platform,
            schema.channel_credentials.c.status,
            schema.channel_credentials.c.metadata,
            schema.channel_credentials.c.scopes,
            schema.channel_credentials.c.verified_at,
            schema.channel_credentials.c.expires_at,
            schema.channel_credentials.c.revoked_at,
        ).where(
            schema.channel_credentials.c.channel_id == channel_id,
            schema.channel_credentials.c.platform == platform,
        )
    ).first()
    if row is None:
        return {"platform": platform, "connected": False}

    metadata = row.metadata or {}
    return {
        "platform": row.platform,
        "connected": row.revoked_at is None,
        "status": row.status,
        "account_id": metadata.get("account_id"),
        "account_handle": metadata.get("account_handle"),
        "capabilities": sorted(str(scope) for scope in (row.scopes or [])),
        "verified_at": _iso(row.verified_at),
        "expires_at": _iso(row.expires_at),
        "revoked_at": _iso(row.revoked_at),
    }


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, dt.datetime) else None


def _selected_options(row) -> dict[str, Any]:
    """The creator's choices that drive production, and nothing else."""
    return {
        "stream_key": row.stream_key,
        "brief": row.brief or {},
        "profile_override": row.profile_override or {},
        "approval_override": row.approval_override or {},
        "max_authorized_cost_cents": row.max_authorized_cost_cents,
    }


def _resolve_config(conn, row):
    """The layer stack a start will pin: workspace, project, stream, item."""
    return profiles.resolve_for_draft(
        conn,
        row.project_id,
        stream_key=row.stream_key,
        override=row.profile_override or None,
    )


def _inputs_for(conn, row, *, pricing: Pricing) -> dict[str, Any]:
    config = _resolve_config(conn, row)
    return {
        "draft_revision": row.revision,
        "draft_status": row.status,
        "effective_config_hash": getattr(config, "content_hash", None),
        "selected_options": _selected_options(row),
        "references": _references_summary(conn, row.id),
        "pricing": pricing.snapshot(),
        "connection": _connection_snapshot(conn, row.project_id, row.stream_key),
        "budget_snapshot": _budget_snapshot(conn, row.project_id),
    }


def fingerprint_inputs(
    conn, *, actor_id: str, draft_id: str, pricing: Pricing = DEFAULT_PRICING
) -> dict[str, Any]:
    """Every input a preview's freshness has to track."""
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    return _inputs_for(conn, row, pricing=pricing)


def compute_fingerprint(inputs: Mapping[str, Any]) -> str:
    """Stable hash of the freshness inputs.

    Key order and whitespace cannot change it; any value can.
    """
    blob = json.dumps(inputs, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _stored_pricing(conn, *, draft_id: str, fingerprint: str) -> dict[str, Any] | None:
    row = conn.execute(
        select(schema.draft_cost_previews.c.assumptions).where(
            schema.draft_cost_previews.c.draft_id == draft_id,
            schema.draft_cost_previews.c.fingerprint == fingerprint,
        )
    ).first()
    if row is None:
        return None
    return (row.assumptions or {}).get("pricing")


def is_fresh(conn, *, actor_id: str, draft_id: str, fingerprint: str) -> bool:
    """Whether a stored fingerprint still describes the draft as it is now.

    Compared against the pricing the stored preview was built from, not against
    whatever `DEFAULT_PRICING` happens to be: re-pricing a stored estimate with
    today's rates would call a preview fresh that nobody ever computed.

    Comparison, never deletion. The superseded preview stays on the record.
    """
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    stored = _stored_pricing(conn, draft_id=draft_id, fingerprint=fingerprint)
    if stored is None:
        return False
    inputs = _inputs_for(conn, row, pricing=DEFAULT_PRICING)
    inputs["pricing"] = stored
    return compute_fingerprint(inputs) == fingerprint


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------


def _insert_ignoring_duplicates(conn, values: dict[str, Any]) -> None:
    """Store this fingerprint, leaving every earlier one in place.

    Dialect-native conflict handling rather than catching `IntegrityError`
    after a select: on PostgreSQL a raised constraint violation aborts the
    surrounding transaction, so the caller would lose unrelated work it had
    already done in the same unit.
    """
    table = schema.draft_cost_previews
    conflict = ["draft_id", "fingerprint"]
    if conn.dialect.name == "postgresql":
        statement = (
            postgresql_insert(table).values(**values).on_conflict_do_nothing(
                index_elements=conflict
            )
        )
    elif conn.dialect.name == "sqlite":
        statement = (
            sqlite_insert(table).values(**values).on_conflict_do_nothing(
                index_elements=conflict
            )
        )
    else:
        statement = table.insert().values(**values)
    conn.execute(statement)


def _persist(
    conn, *, draft_id: str, revision: int, preview: DraftPreview, created_at: dt.datetime
) -> None:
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
        # The stored record is internal: it carries the pricing identity the
        # creator-facing assumptions deliberately omit, because freshness and
        # audit both need to know which rates produced this estimate.
        "assumptions": {
            "creator": preview.assumptions,
            "pricing": preview.pricing_snapshot,
        },
        "unpriced_stages": preview.unpriced_stages,
        "currency": preview.currency,
        "budget_snapshot": preview.budget_snapshot,
        "created_at": created_at,
    }
    _insert_ignoring_duplicates(conn, values)


# --------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------


def _unpriced_problem() -> BriefProblem:
    return BriefProblem(
        code="cost.unpriced_stage",
        field="preview",
        message="All paid production stages need a price.",
        recovery="Adjust cost",
    )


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
    config = _resolve_config(conn, row)
    brief = row.brief or {}

    stages = estimate_stage_bounds(config, brief, pricing=pricing)
    unpriced = [stage.key for stage in stages if not stage.priced]
    inputs = _inputs_for(conn, row, pricing=pricing)
    moment = now or dt.datetime.now(dt.timezone.utc)

    preview = DraftPreview(
        low_cents=sum(stage.low_cents for stage in stages),
        likely_cents=sum(stage.likely_cents for stage in stages),
        high_cents=sum(stage.high_cents for stage in stages),
        stages=stages,
        assumptions=summarise_assumptions(config, brief, pricing=pricing),
        unpriced_stages=unpriced,
        currency=CURRENCY,
        created_at=moment.isoformat(),
        fingerprint=compute_fingerprint(inputs),
        budget_snapshot=inputs["budget_snapshot"],
        pricing_snapshot=inputs["pricing"],
        problems=[_unpriced_problem()] if unpriced else [],
    )
    _persist(
        conn, draft_id=draft_id, revision=row.revision,
        preview=preview, created_at=moment,
    )
    return preview
