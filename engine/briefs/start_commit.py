"""Commit outcome classification for durable production starts."""

from __future__ import annotations

from sqlalchemy.exc import SQLAlchemyError

from engine.briefs.start_operations import operation_for_key
from engine.briefs.start_types import StartConflict


def commit_binding(transaction) -> None:
    transaction.commit()


def commit_materialization(transaction) -> None:
    transaction.commit()


def rollback_if_active(transaction) -> bool:
    try:
        if not transaction.is_active:
            return False
        transaction.rollback()
        return True
    except SQLAlchemyError:
        return False


def binding_is_durable(
    engine,
    *,
    actor_id: str,
    draft_id: str,
    operation_key: str,
    request_hash: str,
) -> bool | None:
    """Distinguish an absent binding from an outcome that remains unreadable."""
    try:
        with engine.connect() as conn:
            operation = operation_for_key(
                conn,
                actor_id=actor_id,
                operation_key=operation_key,
            )
    except SQLAlchemyError:
        return None
    if operation is None:
        return False
    if (
        operation.kind != "start"
        or operation.draft_id != draft_id
        or operation.request_hash != request_hash
    ):
        raise StartConflict("start operation key is already in use")
    return True
