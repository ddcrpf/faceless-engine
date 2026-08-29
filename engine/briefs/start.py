"""Atomic, idempotent transition from a creator draft into production."""

from __future__ import annotations

from sqlalchemy.exc import SQLAlchemyError

from engine.briefs.preview import PreviewConflict, preview_draft
from engine.briefs.service import DraftNotFound
from engine.briefs.start_context import (
    StartFacts,
    StartRevisionConflict,
    StartValidationError,
    member_draft,
    verify_start_authorization,
)
from engine.briefs.start_materialize import materialize_authorized_start
from engine.briefs.start_operations import (
    get_start_outcome,
    operation_result,
    reconcile_uncertain,
    record_followup_operation,
    request_hash,
    require_operation_key,
    result_for_start,
    start_for_draft,
    uncertain_for_draft,
)
from engine.briefs.start_projection import production_detail
from engine.briefs.start_types import StartConflict, StartResult
from engine.profiles.config import ProfileError

__all__ = [
    "StartConflict",
    "StartResult",
    "StartRevisionConflict",
    "StartValidationError",
    "get_start_outcome",
    "production_detail",
    "start_production",
]


def start_production(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
) -> StartResult:
    """Validate and materialize one production in the caller's transaction."""
    try:
        return _start_production(
            conn,
            actor_id=actor_id,
            draft_id=draft_id,
            expected_revision=expected_revision,
            operation_key=operation_key,
            maximum_cost_cents=maximum_cost_cents,
        )
    except (
        DraftNotFound,
        StartConflict,
        StartRevisionConflict,
        StartValidationError,
    ):
        raise
    except (PreviewConflict, ProfileError):
        raise StartValidationError([]) from None
    except SQLAlchemyError:
        raise StartConflict("production start could not be completed safely") from None


def _start_production(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
) -> StartResult:
    require_operation_key(operation_key)
    draft = member_draft(conn, actor_id=actor_id, draft_id=draft_id, lock=True)
    digest = request_hash(
        actor_id=actor_id,
        project_id=draft.project_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
        maximum_cost_cents=maximum_cost_cents,
    )
    replay = operation_result(
        conn,
        actor_id=actor_id,
        project_id=draft.project_id,
        draft_id=draft_id,
        operation_key=operation_key,
        request_hash=digest,
    )
    if replay is not None:
        return replay
    uncertain = uncertain_for_draft(conn, draft_id)
    if uncertain is not None:
        return reconcile_uncertain(conn, uncertain)

    existing = start_for_draft(conn, draft_id)
    if existing is not None:
        result = result_for_start(existing)
        record_followup_operation(
            conn,
            actor_id=actor_id,
            project_id=draft.project_id,
            draft_id=draft_id,
            operation_key=operation_key,
            request_hash=digest,
            result=result,
        )
        return result
    if draft.revision != expected_revision:
        raise StartRevisionConflict(int(draft.revision))

    preview = preview_draft(conn, actor_id=actor_id, draft_id=draft_id)
    authorization: StartFacts = verify_start_authorization(
        conn,
        actor_id=actor_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
        operation_key=operation_key,
        maximum_cost_cents=maximum_cost_cents,
        preview=preview,
        request_hash=digest,
    )
    return materialize_authorized_start(conn, authorization)
