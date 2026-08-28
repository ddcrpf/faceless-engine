"""Durable identities for production-draft mutations."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from engine import schema


class OperationConflict(RuntimeError):
    pass


class RevisionConflict(RuntimeError):
    def __init__(self, latest: dict[str, Any]):
        super().__init__("draft changed elsewhere")
        self.latest = latest


class DraftImmutable(RuntimeError):
    pass


class DraftNotFound(RuntimeError):
    pass


def canonical_operation_hash(
    *,
    actor_id: str,
    project_id: str,
    kind: str,
    draft_id: str | None,
    expected_revision: int | None,
    body: Mapping[str, Any] | None,
) -> str:
    identity = {
        "actor_id": actor_id,
        "body": body,
        "draft_id": draft_id,
        "expected_revision": expected_revision,
        "kind": kind,
        "project_id": project_id,
    }
    _require_json_value(identity)
    try:
        encoded = json.dumps(
            identity,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise OperationConflict("draft operation request is invalid") from None
    return hashlib.sha256(encoded).hexdigest()


def execute_operation(
    conn,
    *,
    actor_id: str,
    project_id: str,
    operation_key: str,
    kind: str,
    draft_id: str | None,
    expected_revision: int | None,
    body: Mapping[str, Any] | None,
    mutate: Callable[[], tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    if not isinstance(operation_key, str) or not operation_key.strip():
        raise OperationConflict("draft operation key is required")
    request_hash = canonical_operation_hash(
        actor_id=actor_id,
        project_id=project_id,
        kind=kind,
        draft_id=draft_id,
        expected_revision=expected_revision,
        body=body,
    )
    try:
        existing = _find_operation(
            conn, actor_id=actor_id, operation_key=operation_key
        )
        if existing is not None:
            return _replay(
                existing,
                actor_id=actor_id,
                project_id=project_id,
                kind=kind,
                draft_id=draft_id,
                request_hash=request_hash,
            )
        try:
            with conn.begin_nested():
                result_draft_id, result = mutate()
                _require_json_value(result)
                conn.execute(
                    schema.draft_operations.insert().values(
                        id=str(uuid.uuid4()),
                        actor_user_id=actor_id,
                        project_id=project_id,
                        operation_key=operation_key,
                        kind=kind,
                        request_hash=request_hash,
                        state="committed",
                        draft_id=result_draft_id,
                        result=result,
                    )
                )
            return result
        except IntegrityError:
            existing = _find_operation(
                conn, actor_id=actor_id, operation_key=operation_key
            )
            if existing is not None:
                return _replay(
                    existing,
                    actor_id=actor_id,
                    project_id=project_id,
                    kind=kind,
                    draft_id=draft_id,
                    request_hash=request_hash,
                )
            raise OperationConflict("draft operation could not be committed") from None
        except (RevisionConflict, DraftImmutable):
            existing = _find_operation(
                conn, actor_id=actor_id, operation_key=operation_key
            )
            if existing is not None:
                return _replay(
                    existing,
                    actor_id=actor_id,
                    project_id=project_id,
                    kind=kind,
                    draft_id=draft_id,
                    request_hash=request_hash,
                )
            raise
    except (OperationConflict, RevisionConflict, DraftImmutable, DraftNotFound):
        raise
    except SQLAlchemyError:
        raise OperationConflict("draft operation could not be completed safely") from None


def _find_operation(conn, *, actor_id: str, operation_key: str):
    return conn.execute(
        select(schema.draft_operations).where(
            schema.draft_operations.c.actor_user_id == actor_id,
            schema.draft_operations.c.operation_key == operation_key,
        )
    ).first()


def _replay(
    operation,
    *,
    actor_id: str,
    project_id: str,
    kind: str,
    draft_id: str | None,
    request_hash: str,
) -> dict[str, Any]:
    if (
        operation.actor_user_id != actor_id
        or operation.project_id != project_id
        or operation.kind != kind
        or operation.request_hash != request_hash
        or operation.state != "committed"
        or not isinstance(operation.result, Mapping)
    ):
        raise OperationConflict("draft operation key is already in use")
    return dict(operation.result)


def _require_json_value(value: Any) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise OperationConflict("draft operation request is invalid")
        return
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise OperationConflict("draft operation request is invalid")
        for item in value.values():
            _require_json_value(item)
        return
    if isinstance(value, list):
        for item in value:
            _require_json_value(item)
        return
    raise OperationConflict("draft operation request is invalid")
