"""Resolve every mutable fact that authorizes a production start."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from engine import schema
from engine.briefs.preview import DraftPreview, is_fresh
from engine.briefs.reference_contracts import project_reference
from engine.briefs.service import DraftNotFound
from engine.briefs.start_checks import (
    budget_limits,
    cents,
    channel_problem,
    connection,
    form_key,
    resolve_config,
    safe_destination,
    stream_platform,
    support_problem,
)
from engine.briefs.validation import BriefProblem, DraftValidationContext, validate_draft
from engine.profiles.config import EffectiveConfig


@dataclass(frozen=True)
class StartFacts:
    actor_id: str
    draft_id: str
    project_id: str
    expected_revision: int
    operation_key: str
    request_hash: str
    maximum_cost_cents: int
    channel_id: str
    stream_key: str
    form_key: str
    config: EffectiveConfig
    cost_preview_id: str
    brief_snapshot: dict[str, Any]
    destination_snapshot: dict[str, Any]
    approval_snapshot: dict[str, Any]
    rights_snapshot: dict[str, Any]


class StartValidationError(RuntimeError):
    def __init__(self, problems: list[BriefProblem]):
        self.problems = problems
        super().__init__("production cannot start yet")


class StartRevisionConflict(RuntimeError):
    def __init__(self, latest_revision: int):
        self.latest_revision = latest_revision
        super().__init__("draft changed elsewhere")


def member_draft(conn, *, actor_id: str, draft_id: str, lock: bool = False):
    statement = (
        select(schema.production_drafts)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.production_drafts.c.project_id,
        )
        .where(
            schema.production_drafts.c.id == draft_id,
            schema.project_members.c.user_id == actor_id,
        )
    )
    if lock and conn.dialect.name == "postgresql":
        statement = statement.with_for_update(of=schema.production_drafts)
    row = conn.execute(statement).first()
    if row is None:
        raise DraftNotFound("draft is unavailable")
    return row


def verify_start_authorization(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
    preview: DraftPreview,
    request_hash: str | None = None,
) -> StartFacts:
    """Return materialization facts only after every current check passes.

    `preview` is explicit so the zero-spend estimator stays outside the
    materializer. The public service always supplies a freshly computed real
    preview. Tests may supply synthetic priced evidence to exercise the
    otherwise unreachable post-authorization mechanics while Task 5 remains
    intentionally fail-closed.
    """
    from engine.briefs.operations import canonical_operation_hash

    draft = member_draft(conn, actor_id=actor_id, draft_id=draft_id, lock=True)
    if draft.revision != expected_revision:
        raise StartRevisionConflict(int(draft.revision))

    project = conn.execute(
        select(schema.projects).where(schema.projects.c.id == draft.project_id)
    ).first()
    channel = conn.execute(
        select(schema.channels).where(schema.channels.c.project_id == draft.project_id)
    ).first()
    streams = conn.execute(
        select(schema.project_streams).where(
            schema.project_streams.c.project_id == draft.project_id
        )
    ).all()
    references = conn.execute(
        select(schema.production_draft_references).where(
            schema.production_draft_references.c.draft_id == draft_id
        )
    ).all()
    projected_references = [project_reference(row) for row in references]
    validation_references = [
        {
            "source_kind": row.source_kind,
            "source_value": row.source_value,
            "storage_uri": row.storage_uri,
            "intended_use": row.intended_use,
            "rights_status": row.rights_status,
            "attribution": row.attribution,
            "restrictions": row.restrictions,
            "may_publish": projected["may_publish"],
        }
        for row, projected in zip(references, projected_references, strict=True)
    ]
    config = resolve_config(conn, draft)
    connection_snapshot, connection_matches = connection(
        conn,
        project_id=draft.project_id,
        channel_id=channel.id if channel else None,
        stream_key=draft.stream_key,
    )

    unavailable_channel = channel_problem(channel)
    limits = budget_limits(conn, channel.id if channel else None)
    preview_row = conn.execute(
        select(schema.draft_cost_previews).where(
            schema.draft_cost_previews.c.draft_id == draft_id,
            schema.draft_cost_previews.c.fingerprint == preview.fingerprint,
        )
    ).first()
    preview_fresh = bool(
        preview_row
        and is_fresh(
            conn,
            actor_id=actor_id,
            draft_id=draft_id,
            fingerprint=preview.fingerprint,
        )
    )
    existing = conn.execute(
        select(schema.production_starts.c.id).where(schema.production_starts.c.draft_id == draft_id)
    ).first()
    approval = (
        dict(draft.approval_override or {})
        if isinstance(draft.approval_override, Mapping)
        else draft.approval_override
    )
    context = DraftValidationContext(
        member=True,
        project_active=bool(project and project.status == "active"),
        project_id=draft.project_id,
        stream_key=draft.stream_key,
        streams=[dict(row._mapping) for row in streams],
        connection=connection_snapshot,
        connection_project_matches=connection_matches,
        brief=draft.brief,
        effective_config=config,
        profile_override=draft.profile_override,
        references=validation_references,
        approval_policy=approval,
        approval_safeguards_preserved=True,
        preview=preview.as_validation_payload(fresh=preview_fresh),
        max_authorized_cost_cents=maximum_cost_cents,
        item_cost_limit_cents=limits["item_limit_cents"],
        budget_remaining_cents=limits["remaining_cents"],
        budget_allows_start=limits["allowed"],
        already_started=existing is not None,
    )
    problems = validate_draft(context)
    if unavailable_channel is not None:
        problems.append(unavailable_channel)
    if project is not None and project.platform != stream_platform(draft.stream_key):
        problems.append(
            BriefProblem(
                code="destination.project_platform_mismatch",
                field="stream_key",
                message="Choose a destination that matches this project account.",
                recovery="Choose a destination",
            )
        )
    if draft.max_authorized_cost_cents is not None and (
        not cents(draft.max_authorized_cost_cents)
        or maximum_cost_cents > draft.max_authorized_cost_cents
    ):
        problems.append(
            BriefProblem(
                code="cost.creator_max_exceeded",
                field="max_authorized_cost_cents",
                message="The requested maximum is higher than the saved creator limit.",
                recovery="Adjust cost",
            )
        )
    if problems:
        raise StartValidationError(problems)
    if channel is None or config is None or preview_row is None:
        raise StartValidationError([support_problem()])

    body = {"maximum_cost_cents": maximum_cost_cents}
    digest = request_hash or canonical_operation_hash(
        actor_id=actor_id,
        project_id=draft.project_id,
        kind="start",
        draft_id=draft_id,
        expected_revision=expected_revision,
        body=body,
    )
    selected_form = form_key(conn, channel.id, config, draft.brief or {})
    rights_snapshot = {
        "references": [
            {
                key: reference.get(key)
                for key in (
                    "id",
                    "intended_use",
                    "rights_status",
                    "attribution",
                    "restrictions",
                    "may_publish",
                    "rights_review_required",
                )
            }
            for reference in projected_references
        ]
    }
    return StartFacts(
        actor_id=actor_id,
        draft_id=draft_id,
        project_id=draft.project_id,
        expected_revision=expected_revision,
        operation_key=operation_key,
        request_hash=digest,
        maximum_cost_cents=maximum_cost_cents,
        channel_id=channel.id,
        stream_key=draft.stream_key,
        form_key=selected_form,
        config=config,
        cost_preview_id=preview_row.id,
        brief_snapshot={
            "working_title": draft.working_title,
            "stream_key": draft.stream_key,
            **dict(draft.brief or {}),
            "references": projected_references,
        },
        destination_snapshot=safe_destination(connection_snapshot),
        approval_snapshot={
            "policy": approval or {},
            "safeguards_preserved": True,
        },
        rights_snapshot=rights_snapshot,
    )
