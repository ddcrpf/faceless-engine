"""Durable start-operation replay and uncertain-outcome reconciliation."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from engine import schema
from engine.briefs.operations import canonical_operation_hash
from engine.briefs.service import DraftNotFound
from engine.briefs.start_types import StartConflict, StartResult

_UNCERTAIN_MAX_AGE = dt.timedelta(seconds=30)


def operation_for_key(conn, *, actor_id: str, operation_key: str):
    return conn.execute(
        select(schema.draft_operations).where(
            schema.draft_operations.c.actor_user_id == actor_id,
            schema.draft_operations.c.operation_key == operation_key,
        )
    ).first()


def operation_result(
    conn, *, actor_id: str, project_id: str, draft_id: str, operation_key: str, request_hash: str
) -> StartResult | None:
    operation = operation_for_key(conn, actor_id=actor_id, operation_key=operation_key)
    if operation is None:
        return None
    if (
        operation.project_id != project_id
        or operation.draft_id != draft_id
        or operation.kind != "start"
        or operation.request_hash != request_hash
    ):
        raise StartConflict("start operation key is already in use")
    return (
        reconcile_uncertain(conn, operation)
        if operation.state == "uncertain"
        else stored_result(operation)
    )


def get_start_outcome(conn, *, actor_id: str, operation_key: str) -> StartResult:
    operation = operation_for_key(conn, actor_id=actor_id, operation_key=operation_key)
    if (
        operation is None
        or operation.kind != "start"
        or operation.draft_id is None
        or not _lock_member_draft(conn, actor_id, operation.project_id, operation.draft_id)
    ):
        raise DraftNotFound("start outcome is unavailable")
    if operation.state != "uncertain":
        return stored_result(operation)
    result = reconcile_uncertain(conn, operation)
    if result.outcome != "checking_outcome" or not uncertain_expired(operation):
        return result
    discard_unresolved_operation(conn, operation.id)
    return StartResult("retry_safe", None, "try_again_safely")


def reconcile_uncertain(conn, operation) -> StartResult:
    start = conn.execute(
        select(schema.production_starts).where(
            (schema.production_starts.c.operation_id == operation.id)
            | (schema.production_starts.c.draft_id == operation.draft_id)
        )
    ).first()
    if start is None:
        return StartResult("checking_outcome", None, "checking_outcome")
    result = result_for_start(start)
    conn.execute(
        schema.draft_operations.update()
        .where(
            schema.draft_operations.c.id == operation.id,
            schema.draft_operations.c.state == "uncertain",
        )
        .values(state="committed", result=result.as_payload())
    )
    return result


def record_followup_operation(
    conn,
    *,
    actor_id: str,
    project_id: str,
    draft_id: str,
    operation_key: str,
    request_hash: str,
    result: StartResult,
) -> None:
    try:
        with conn.begin_nested():
            conn.execute(
                schema.draft_operations.insert().values(
                    id=str(uuid.uuid4()),
                    actor_user_id=actor_id,
                    project_id=project_id,
                    operation_key=operation_key,
                    kind="start",
                    request_hash=request_hash,
                    state="committed",
                    draft_id=draft_id,
                    result=result.as_payload(),
                    created_at=_now(),
                )
            )
    except IntegrityError:
        replay = operation_result(
            conn,
            actor_id=actor_id,
            project_id=project_id,
            draft_id=draft_id,
            operation_key=operation_key,
            request_hash=request_hash,
        )
        if replay != result:
            raise StartConflict("start operation could not be reconciled") from None


def reserve_operation(
    conn,
    *,
    actor_id: str,
    project_id: str,
    draft_id: str,
    operation_key: str,
    request_hash: str,
) -> str:
    """Durably bind one start identity before its commit outcome can be uncertain."""
    operation_id = str(uuid.uuid4())
    conn.execute(
        schema.draft_operations.insert().values(
            id=operation_id,
            actor_user_id=actor_id,
            project_id=project_id,
            operation_key=operation_key,
            kind="start",
            request_hash=request_hash,
            state="uncertain",
            draft_id=draft_id,
            result=None,
            created_at=_now(),
        )
    )
    return operation_id


def mark_operation_committed(conn, operation_id: str, result: StartResult) -> None:
    changed = conn.execute(
        schema.draft_operations.update()
        .where(
            schema.draft_operations.c.id == operation_id,
            schema.draft_operations.c.kind == "start",
            schema.draft_operations.c.state == "uncertain",
        )
        .values(state="committed", result=result.as_payload())
    )
    if changed.rowcount == 1:
        return
    operation = conn.execute(
        select(schema.draft_operations).where(schema.draft_operations.c.id == operation_id)
    ).first()
    if operation is None or operation.state != "committed" or stored_result(operation) != result:
        raise StartConflict("start operation could not be committed safely")


def discard_unresolved_operation(conn, operation_id: str) -> None:
    """Remove a binding only after a determinate pre-commit failure."""
    has_start = conn.execute(
        select(schema.production_starts.c.id).where(
            schema.production_starts.c.operation_id == operation_id
        )
    ).first()
    if has_start is not None:
        return
    conn.execute(
        schema.draft_operations.delete().where(
            schema.draft_operations.c.id == operation_id,
            schema.draft_operations.c.state == "uncertain",
        )
    )


def start_for_draft(conn, draft_id: str):
    return conn.execute(
        select(schema.production_starts).where(schema.production_starts.c.draft_id == draft_id)
    ).first()


def uncertain_for_draft(conn, draft_id: str):
    return conn.execute(
        select(schema.draft_operations).where(
            schema.draft_operations.c.draft_id == draft_id,
            schema.draft_operations.c.kind == "start",
            schema.draft_operations.c.state == "uncertain",
        )
    ).first()


def uncertain_expired(operation, *, now: dt.datetime | None = None) -> bool:
    created_at = operation.created_at
    if not isinstance(created_at, dt.datetime):
        return True
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=dt.timezone.utc)
    moment = now or _now()
    age = moment - created_at.astimezone(dt.timezone.utc)
    return age < dt.timedelta(0) or age >= _UNCERTAIN_MAX_AGE


def result_for_start(row) -> StartResult:
    return StartResult("started", row.video_id, "queued_for_writing")


def request_hash(
    *,
    actor_id: str,
    project_id: str,
    draft_id: str,
    expected_revision: int,
    maximum_cost_cents: int,
) -> str:
    return canonical_operation_hash(
        actor_id=actor_id,
        project_id=project_id,
        kind="start",
        draft_id=draft_id,
        expected_revision=expected_revision,
        body={"maximum_cost_cents": maximum_cost_cents},
    )


def require_operation_key(operation_key: str) -> None:
    if not isinstance(operation_key, str) or not operation_key.strip() or len(operation_key) > 200:
        raise StartConflict("a valid start operation key is required")


def stored_result(operation) -> StartResult:
    result = operation.result
    if not isinstance(result, dict):
        raise StartConflict("start operation needs reconciliation")
    try:
        return StartResult(result["outcome"], result.get("video_id"), result["status"])
    except (KeyError, TypeError, ValueError):
        raise StartConflict("start operation needs reconciliation") from None


def _lock_member_draft(conn, actor_id: str, project_id: str, draft_id: str) -> bool:
    statement = (
        select(schema.production_drafts.c.id)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.production_drafts.c.project_id,
        )
        .where(
            schema.production_drafts.c.id == draft_id,
            schema.production_drafts.c.project_id == project_id,
            schema.project_members.c.user_id == actor_id,
        )
    )
    if conn.dialect.name == "postgresql":
        statement = statement.with_for_update(of=schema.production_drafts)
    return conn.execute(statement).first() is not None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)
