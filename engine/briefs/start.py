"""Atomic, idempotent transition from a creator draft into production."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from engine.briefs.preview import PreviewConflict, preview_draft
from engine.briefs.service import DraftNotFound
from engine.briefs.start_checks import preview_problem, support_problem
from engine.briefs.start_commit import binding_is_durable, durable_start_result
from engine.briefs.start_commit import commit_binding as _commit_binding
from engine.briefs.start_commit import commit_materialization as _commit_materialization
from engine.briefs.start_commit import rollback_if_active as _rollback_if_active
from engine.briefs.start_context import (
    StartFacts,
    StartRevisionConflict,
    StartValidationError,
    member_draft,
    verify_start_authorization,
)
from engine.briefs.start_materialize import materialize_authorized_start
from engine.briefs.start_operations import (
    discard_unresolved_operation,
    get_start_outcome,
    operation_for_key,
    operation_result,
    reconcile_uncertain,
    record_followup_operation,
    request_hash,
    require_operation_key,
    reserve_operation,
    result_for_start,
    start_for_draft,
    uncertain_expired,
    uncertain_for_draft,
)
from engine.briefs.start_projection import production_detail
from engine.briefs.start_types import StartConflict, StartResult, StartRetryable
from engine.profiles.config import ProfileError

__all__ = [
    "StartConflict",
    "StartResult",
    "StartRevisionConflict",
    "StartRetryable",
    "StartValidationError",
    "get_start_outcome",
    "production_detail",
    "start_production",
]


@dataclass(frozen=True)
class _Binding:
    operation_id: str
    request_hash: str


def start_production(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
) -> StartResult:
    """Own binding and materialization commits for one start attempt."""
    if conn.in_transaction():
        raise StartConflict("production start requires an idle database connection")
    require_operation_key(operation_key)
    binding, existing = _bind_start(
        conn,
        actor_id=actor_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
        operation_key=operation_key,
        maximum_cost_cents=maximum_cost_cents,
    )
    if existing is not None:
        return existing
    if binding is None:
        return _checking()
    return _materialize_start(
        conn,
        binding=binding,
        actor_id=actor_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
        operation_key=operation_key,
        maximum_cost_cents=maximum_cost_cents,
    )


def _bind_start(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
) -> tuple[_Binding | None, StartResult | None]:
    transaction = conn.begin()
    try:
        binding, result = _bind_in_transaction(
            conn,
            actor_id=actor_id,
            draft_id=draft_id,
            expected_revision=expected_revision,
            operation_key=operation_key,
            maximum_cost_cents=maximum_cost_cents,
        )
    except (DraftNotFound, StartConflict, StartRevisionConflict):
        transaction.rollback()
        raise
    except SQLAlchemyError:
        transaction.rollback()
        raise StartConflict("production start could not be bound safely") from None
    try:
        _commit_binding(transaction)
    except SQLAlchemyError:
        if _rollback_if_active(transaction):
            raise StartRetryable("production start can be retried safely") from None
        if binding is None:
            return None, _resolved_followup(conn, draft_id)
        durable = binding_is_durable(
            conn.engine,
            actor_id=actor_id,
            draft_id=draft_id,
            operation_key=operation_key,
            request_hash=binding.request_hash,
        )
        if durable is False:
            raise StartRetryable("production start can be retried safely") from None
        return None, _checking()
    return binding, result


def _bind_in_transaction(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
) -> tuple[_Binding | None, StartResult | None]:
    draft = member_draft(conn, actor_id=actor_id, draft_id=draft_id, lock=True)
    digest = request_hash(
        actor_id=actor_id,
        project_id=draft.project_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
        maximum_cost_cents=maximum_cost_cents,
    )
    operation = operation_for_key(
        conn,
        actor_id=actor_id,
        operation_key=operation_key,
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
        if (
            replay.outcome == "checking_outcome"
            and operation is not None
            and uncertain_expired(operation)
        ):
            return _Binding(operation.id, digest), None
        return None, replay
    uncertain = uncertain_for_draft(conn, draft_id)
    if uncertain is not None:
        reconciled = reconcile_uncertain(conn, uncertain)
        if reconciled.outcome != "checking_outcome":
            return None, reconciled
        if not uncertain_expired(uncertain):
            raise StartConflict("another start is still reconciling")
        discard_unresolved_operation(conn, uncertain.id)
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
        return None, result
    if draft.revision != expected_revision:
        raise StartRevisionConflict(int(draft.revision))
    try:
        with conn.begin_nested():
            operation_id = reserve_operation(
                conn,
                actor_id=actor_id,
                project_id=draft.project_id,
                draft_id=draft_id,
                operation_key=operation_key,
                request_hash=digest,
            )
    except IntegrityError:
        replay = operation_result(
            conn,
            actor_id=actor_id,
            project_id=draft.project_id,
            draft_id=draft_id,
            operation_key=operation_key,
            request_hash=digest,
        )
        if replay is None:
            raise StartConflict("production start could not be bound safely") from None
        return None, replay
    return _Binding(operation_id, digest), None


def _materialize_start(
    conn,
    *,
    binding: _Binding,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    maximum_cost_cents: int,
) -> StartResult:
    transaction = conn.begin()
    try:
        preview = preview_draft(conn, actor_id=actor_id, draft_id=draft_id)
        authorization: StartFacts = verify_start_authorization(
            conn,
            actor_id=actor_id,
            draft_id=draft_id,
            expected_revision=expected_revision,
            operation_key=operation_key,
            maximum_cost_cents=maximum_cost_cents,
            preview=preview,
            request_hash=binding.request_hash,
        )
        result = materialize_authorized_start(
            conn,
            authorization,
            operation_id=binding.operation_id,
        )
    except (DraftNotFound, StartConflict, StartRevisionConflict, StartValidationError):
        transaction.rollback()
        _discard_binding(conn, binding.operation_id)
        raise
    except PreviewConflict:
        transaction.rollback()
        _discard_binding(conn, binding.operation_id)
        raise StartValidationError([preview_problem()]) from None
    except ProfileError:
        transaction.rollback()
        _discard_binding(conn, binding.operation_id)
        raise StartValidationError([support_problem()]) from None
    except SQLAlchemyError:
        transaction.rollback()
        _discard_binding(conn, binding.operation_id)
        raise StartConflict("production start could not be completed safely") from None
    try:
        _commit_materialization(transaction)
    except SQLAlchemyError:
        if _rollback_if_active(transaction):
            _discard_binding(conn, binding.operation_id)
            raise StartRetryable("production start can be retried safely") from None
        return _checking()
    return result


def _discard_binding(conn, operation_id: str) -> None:
    if conn.in_transaction():
        conn.rollback()
    with conn.begin():
        discard_unresolved_operation(conn, operation_id)


def _resolved_followup(conn, draft_id: str) -> StartResult:
    """A key bound to an already-started draft resolves to that production."""
    started = durable_start_result(conn.engine, draft_id=draft_id)
    return _checking() if started is None else started


def _checking() -> StartResult:
    return StartResult("checking_outcome", None, "checking_outcome")
