"""Cost preview for a draft, computed and stored without spending anything.

A preview is the number a creator authorizes a maximum against, so three
properties matter more than precision:

  * it costs nothing to produce. No completion, no HTTP, no storage, no
    credential transport. Only database reads and arithmetic.
  * it resolves the configuration a production start will pin, item override
    included, so the creator's own cost levers reach the estimate.
  * it goes stale honestly. Everything that could move the number or block the
    start is hashed into a fingerprint, including the full pricing content, and
    a stored preview is judged fresh by recomputing that fingerprint against
    current pricing and the current instant. If the rates or the world have
    moved, the stored estimate no longer describes what a start would spend.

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
    ESTIMATOR_VERSION,
    Pricing,
    estimate_stage_bounds,
    limits_digest,
    summarise_assumptions,
)
from engine.briefs.service import DraftNotFound
from engine.briefs.validation import BriefProblem
from engine.profiles.config import EffectiveConfig

__all__ = [
    "CreatorStage",
    "DraftPreview",
    "PreviewConflict",
    "compute_fingerprint",
    "fingerprint_inputs",
    "is_fresh",
    "persisted_preview",
    "preview_draft",
]

#: The provider ledger is denominated in US cents, so an estimate built from it
#: is too. Stated on the record rather than assumed by the reader.
CURRENCY = "USD"


class PreviewConflict(RuntimeError):
    """A stored preview disagrees with the estimate that shares its fingerprint.

    One of the two is wrong and there is no way to tell which, so the preview
    refuses rather than authorizing a start against a number nobody computed.
    """


@dataclass(frozen=True)
class CreatorStage:
    """One stage as a creator sees it. No provider or worker vocabulary."""

    key: str
    label: str
    low_cents: int
    likely_cents: int
    high_cents: int
    units: int
    unit: str
    priced: bool
    unpriced_reason: str | None
    drivers: dict[str, Any]


@dataclass(frozen=True)
class DraftPreview:
    """The creator-facing estimate.

    Deliberately narrower than what is persisted: the pricing snapshot, the
    worker limits, the token ceilings, and the overrun row ids stay on the
    internal record, which is evidence for an audit rather than language for a
    product surface.
    """

    low_cents: int
    likely_cents: int
    high_cents: int
    stages: list[CreatorStage]
    assumptions: dict[str, Any]
    unpriced_stages: list[str]
    currency: str
    created_at: str
    fingerprint: str
    budget: dict[str, Any]
    problems: list[BriefProblem] = field(default_factory=list)

    @property
    def authorizable(self) -> bool:
        """Whether this estimate can support a maximum-cost authorization.

        An unpriced paid stage cannot: the product does not ask a creator to
        approve spend nobody can bound. Every other start condition is decided
        by `validate_draft`, not here.
        """
        return not self.unpriced_stages

    def as_creator_payload(self) -> dict[str, Any]:
        """Everything a product surface may show, and nothing else."""
        return {
            "low_cents": self.low_cents,
            "likely_cents": self.likely_cents,
            "high_cents": self.high_cents,
            "currency": self.currency,
            "created_at": self.created_at,
            "authorizable": self.authorizable,
            "unpriced_stages": list(self.unpriced_stages),
            "assumptions": self.assumptions,
            "budget": self.budget,
            "stages": [
                {
                    "key": stage.key,
                    "label": stage.label,
                    "low_cents": stage.low_cents,
                    "likely_cents": stage.likely_cents,
                    "high_cents": stage.high_cents,
                    "units": stage.units,
                    "unit": stage.unit,
                    "priced": stage.priced,
                    "unpriced_reason": stage.unpriced_reason,
                    "drivers": stage.drivers,
                }
                for stage in self.stages
            ],
        }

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


def _connection_snapshot(
    conn, project_id: str, stream_key: str | None, *, now: dt.datetime
) -> dict[str, Any]:
    """Safe identity and health for the destination this draft publishes to.

    Destination-matched: a connected Instagram account does not make a YouTube
    short startable, so a snapshot that ignored the stream's platform would
    call a preview fresh across a change that actually blocks the start.
    Identity and health only -- never ciphertext, tokens, or scope secrets.

    Usability is derived at `now` rather than read off the row, because a
    credential expires by the clock running out and not by anything being
    written. A snapshot of stored columns alone would keep calling a preview
    fresh after the connection it depends on had already lapsed.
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
    expires_at = row.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
    expired = expires_at is not None and expires_at <= now
    return {
        "platform": row.platform,
        "connected": row.revoked_at is None,
        "usable_now": row.revoked_at is None and not expired and row.verified_at is not None,
        "expired": expired,
        "status": row.status,
        "account_id": metadata.get("account_id"),
        "account_handle": metadata.get("account_handle"),
        "capabilities": sorted(str(scope) for scope in (row.scopes or [])),
        "verified_at": _iso(row.verified_at),
        "expires_at": _iso(row.expires_at),
        "revoked_at": _iso(row.revoked_at),
    }


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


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


def _inputs_for(
    conn, row, *, config: EffectiveConfig, pricing: Pricing, now: dt.datetime
) -> dict[str, Any]:
    """Freshness inputs over one already-resolved configuration.

    The caller resolves; this never resolves again. Two resolutions in one
    computation can straddle a concurrent profile change under READ COMMITTED,
    leaving the estimate, the content hash, and the fingerprint describing
    different configurations.
    """
    return {
        "draft_revision": row.revision,
        "draft_status": row.status,
        "effective_config_hash": getattr(config, "content_hash", None),
        "selected_options": _selected_options(row),
        "references": _references_summary(conn, row.id),
        "pricing": pricing.snapshot(),
        # The formula and the worker ceilings it reads are as much a part of
        # the estimate as the rates: raising a retry budget changes what a
        # start may spend without changing a single price.
        "estimator": {"version": ESTIMATOR_VERSION, "limits": limits_digest()},
        "connection": _connection_snapshot(conn, row.project_id, row.stream_key, now=now),
        "budget_snapshot": _budget_snapshot(conn, row.project_id),
    }


def fingerprint_inputs(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    pricing: Pricing = DEFAULT_PRICING,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Every input a preview's freshness has to track."""
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    return _inputs_for(
        conn, row, config=_resolve_config(conn, row),
        pricing=pricing, now=now or _utcnow(),
    )


def compute_fingerprint(inputs: Mapping[str, Any]) -> str:
    """Stable hash of the freshness inputs.

    Key order and whitespace cannot change it; any value can.
    """
    blob = json.dumps(inputs, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def is_fresh(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    fingerprint: str,
    pricing: Pricing = DEFAULT_PRICING,
    now: dt.datetime | None = None,
) -> bool:
    """Whether a stored fingerprint still describes the world as it is now.

    Compared against *current* pricing and the current instant. An earlier
    version substituted the pricing the stored preview was built from, which
    meant a repricing could never stale anything -- precisely the case an
    authorization has to catch. If the rates have moved, the stored estimate no
    longer describes what a start would spend, so it is stale.

    Comparison, never deletion. The superseded preview stays on the record.
    """
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    current = compute_fingerprint(
        _inputs_for(
            conn, row, config=_resolve_config(conn, row),
            pricing=pricing, now=now or _utcnow(),
        )
    )
    return current == fingerprint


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


def _record_values(
    *, draft_id: str, revision: int, computed: _Computed, created_at: dt.datetime
) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "draft_id": draft_id,
        "draft_revision": revision,
        "fingerprint": computed.fingerprint,
        "low_cents": computed.low_cents,
        "likely_cents": computed.likely_cents,
        "high_cents": computed.high_cents,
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
                "unpriced_reason": stage.unpriced_reason,
                "drivers": stage.drivers,
                # Internal evidence: the ceilings the bound came from.
                "limits": stage.limits,
            }
            for stage in computed.stages
        ],
        # The stored record is internal. It carries the pricing identity and
        # the worker limits the creator-facing preview deliberately omits,
        # because freshness and audit both need to know what produced this.
        "assumptions": {
            "creator": computed.assumptions,
            "pricing": computed.inputs["pricing"],
            "estimator": computed.inputs["estimator"],
        },
        "unpriced_stages": computed.unpriced,
        "currency": CURRENCY,
        "budget_snapshot": computed.inputs["budget_snapshot"],
        "created_at": created_at,
    }


def _persist_and_read_winner(conn, values: dict[str, Any]):
    """Insert unless this fingerprint is already stored, then read what won.

    Returning the freshly built object instead of the stored row would hand a
    creator a timestamp and totals that differ from the row a start will later
    cite. The winner is immutable, so reading it back is the only way to be
    sure what was authorized.
    """
    _insert_ignoring_duplicates(conn, values)
    row = conn.execute(
        select(schema.draft_cost_previews).where(
            schema.draft_cost_previews.c.draft_id == values["draft_id"],
            schema.draft_cost_previews.c.fingerprint == values["fingerprint"],
        )
    ).first()
    if row is None:
        raise PreviewConflict("the stored cost preview could not be read back")
    return row


#: Everything a fingerprint determines. `id` is generated per attempt and
#: `created_at` belongs to whichever writer won, so those two are expected to
#: differ on a replay; every other column is a function of the inputs and must
#: match, or the stored row is not the estimate being shown.
_DETERMINISTIC_COLUMNS = (
    "draft_id",
    "draft_revision",
    "fingerprint",
    "low_cents",
    "likely_cents",
    "high_cents",
    "stage_breakdown",
    "assumptions",
    "unpriced_stages",
    "currency",
    "budget_snapshot",
)


def _canonical(value: Any) -> str:
    """Order- and whitespace-independent form, for comparing stored JSON."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _verify_winner(row, values: dict[str, Any]) -> None:
    """The stored row and this estimate share a fingerprint, so they must agree.

    Compared across every deterministic column rather than the totals alone: a
    row can carry the same numbers and a different breakdown, and a creator
    would then be shown reasoning that was never stored.
    """
    for column in _DETERMINISTIC_COLUMNS:
        if _canonical(getattr(row, column)) != _canonical(values[column]):
            raise PreviewConflict(f"stored cost preview disagrees on {column}")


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


def _safe_budget(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Budget as a creator sees it: status and limits, no row identifiers."""
    reasons = {
        "budget.monthly_exceeded": "This project has reached its monthly budget.",
        "budget.item_overrun": (
            "A previous video went over its limit and needs review before new "
            "work starts."
        ),
        "channel.missing": "This project is not ready to produce yet.",
    }
    code = snapshot.get("reason_code")
    safe: dict[str, Any] = {"blocked": bool(snapshot.get("blocked"))}
    if code:
        safe["reason"] = reasons.get(code, "New work cannot start right now.")
    for key in ("monthly_limit_cents", "remaining_cents", "item_limit_cents"):
        if key in snapshot:
            safe[key] = snapshot[key]
    return safe


@dataclass(frozen=True)
class _Computed:
    """What one estimation pass produced, before anything is stored."""

    stages: list[Any]
    assumptions: dict[str, Any]
    unpriced: list[str]
    inputs: dict[str, Any]
    fingerprint: str
    low_cents: int
    likely_cents: int
    high_cents: int


def _compute(conn, row, *, pricing: Pricing, now: dt.datetime) -> _Computed:
    # One resolution, reused for the estimate, the assumptions, the content
    # hash, and the fingerprint, so all four describe the same configuration.
    config = _resolve_config(conn, row)
    brief = row.brief or {}
    stages = estimate_stage_bounds(config, brief, pricing=pricing)
    inputs = _inputs_for(conn, row, config=config, pricing=pricing, now=now)
    return _Computed(
        stages=stages,
        assumptions=summarise_assumptions(config, brief, pricing=pricing),
        unpriced=[stage.key for stage in stages if not stage.priced],
        inputs=inputs,
        fingerprint=compute_fingerprint(inputs),
        low_cents=sum(stage.low_cents for stage in stages),
        likely_cents=sum(stage.likely_cents for stage in stages),
        high_cents=sum(stage.high_cents for stage in stages),
    )


def _from_stored(row) -> DraftPreview:
    """Build the creator-facing preview from the row that actually won."""
    created_at = row.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=dt.timezone.utc)
    stored = row.assumptions or {}
    return DraftPreview(
        low_cents=row.low_cents,
        likely_cents=row.likely_cents,
        high_cents=row.high_cents,
        stages=[
            CreatorStage(
                key=stage["key"],
                label=stage["label"],
                low_cents=stage["low_cents"],
                likely_cents=stage["likely_cents"],
                high_cents=stage["high_cents"],
                units=stage["units"],
                unit=stage["unit"],
                priced=stage["priced"],
                unpriced_reason=stage.get("unpriced_reason"),
                drivers=stage.get("drivers") or {},
            )
            for stage in row.stage_breakdown
        ],
        assumptions=stored.get("creator") or {},
        unpriced_stages=list(row.unpriced_stages or []),
        currency=row.currency,
        created_at=created_at.isoformat(),
        fingerprint=row.fingerprint,
        budget=_safe_budget(row.budget_snapshot or {}),
        problems=[_unpriced_problem()] if row.unpriced_stages else [],
    )


def persisted_preview(
    conn, *, draft_id: str, fingerprint: str
) -> tuple[str, DraftPreview]:
    """Load the immutable preview row that authorization will cite."""
    row = conn.execute(
        select(schema.draft_cost_previews).where(
            schema.draft_cost_previews.c.draft_id == draft_id,
            schema.draft_cost_previews.c.fingerprint == fingerprint,
        )
    ).first()
    if row is None:
        raise PreviewConflict("the stored cost preview is unavailable")
    return row.id, _from_stored(row)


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
    row itself, and the object returned is always built from the stored row --
    including on a replay, where the stored row is the one an earlier call
    wrote.
    """
    row = _draft_or_404(conn, actor_id=actor_id, draft_id=draft_id)
    moment = now or _utcnow()
    computed = _compute(conn, row, pricing=pricing, now=moment)
    values = _record_values(
        draft_id=draft_id, revision=row.revision,
        computed=computed, created_at=moment,
    )
    winner = _persist_and_read_winner(conn, values)
    _verify_winner(winner, values)
    return _from_stored(winner)
