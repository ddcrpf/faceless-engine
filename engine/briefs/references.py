"""Rights-aware, revision-safe production-draft references."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema
from engine.briefs.operations import (
    DraftImmutable,
    DraftNotFound,
    OperationConflict,
    RevisionConflict,
    execute_operation,
)
from engine.briefs.reference_contracts import (
    ReferenceValidationError,
    project_reference,
    validated_reference,
)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024


class ReferenceNotFound(RuntimeError):
    pass


class ReferenceStorageError(RuntimeError):
    pass


@dataclass(frozen=True)
class UploadOperationOutcome:
    state: Literal["absent", "committed", "uncertain"]
    result: dict[str, Any] | None = None


def add_reference(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    request: Mapping[str, Any],
) -> dict[str, Any]:
    current = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
    values = validated_reference(request)

    def mutate() -> tuple[str, dict[str, Any]]:
        revision = _advance_revision(
            conn,
            actor_id=actor_id,
            draft=current,
            expected_revision=expected_revision,
        )
        now = _now()
        reference_id = str(uuid.uuid4())
        conn.execute(
            schema.production_draft_references.insert().values(
                id=reference_id,
                draft_id=draft_id,
                created_at=now,
                updated_at=now,
                **values,
            )
        )
        row = _reference_row(conn, draft_id=draft_id, reference_id=reference_id)
        return draft_id, {"reference": project_reference(row), "draft_revision": revision}

    return _execute_reference_operation(
        conn,
        actor_id=actor_id,
        project_id=current.project_id,
        operation_key=operation_key,
        kind="add_reference",
        draft_id=draft_id,
        expected_revision=expected_revision,
        body=request,
        mutate=mutate,
    )


def list_references(conn, *, actor_id: str, draft_id: str) -> list[dict[str, Any]]:
    """Every reference this draft holds, as a creator may see them.

    Membership-scoped through the same lookup every other reference operation
    uses, so a non-member gets the not-found the rest of the API gives. The
    projection is `project_reference`, which carries the identifier a deletion
    needs and never the storage key behind an upload.
    """
    _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
    rows = conn.execute(
        select(schema.production_draft_references)
        .where(schema.production_draft_references.c.draft_id == draft_id)
        .order_by(schema.production_draft_references.c.created_at,
                  schema.production_draft_references.c.id)
    ).all()
    return [project_reference(row) for row in rows]


def store_upload(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    stream: BinaryIO,
    filename: str | None,
    claimed_media_type: str | None,
    request: Mapping[str, Any],
    uploader: Callable[[Path, str], str] | None = None,
    deleter: Callable[[str], None] | None = None,
    key_deleter: Callable[[str], None] | None = None,
    operation_hash_observer: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    from engine.briefs.reference_uploads import store_upload as _store_upload

    return _store_upload(
        conn,
        actor_id=actor_id,
        draft_id=draft_id,
        expected_revision=expected_revision,
        operation_key=operation_key,
        stream=stream,
        filename=filename,
        claimed_media_type=claimed_media_type,
        request=request,
        uploader=uploader,
        deleter=deleter,
        key_deleter=key_deleter,
        maximum_bytes=MAX_UPLOAD_BYTES,
        chunk_bytes=UPLOAD_CHUNK_BYTES,
        operation_hash_observer=operation_hash_observer,
    )


def remove_reference(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    reference_id: str,
    expected_revision: int,
    operation_key: str,
) -> dict[str, Any]:
    current = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)

    def mutate() -> tuple[str, dict[str, Any]]:
        revision = _advance_revision(
            conn,
            actor_id=actor_id,
            draft=current,
            expected_revision=expected_revision,
        )
        result = conn.execute(
            schema.production_draft_references.delete().where(
                schema.production_draft_references.c.id == reference_id,
                schema.production_draft_references.c.draft_id == draft_id,
            )
        )
        if result.rowcount != 1:
            raise ReferenceNotFound("reference is unavailable")
        return draft_id, {"removed": True, "draft_revision": revision}

    return _execute_reference_operation(
        conn,
        actor_id=actor_id,
        project_id=current.project_id,
        operation_key=operation_key,
        kind="remove_reference",
        draft_id=draft_id,
        expected_revision=expected_revision,
        body={"reference_id": reference_id},
        mutate=mutate,
    )


def reconcile_upload_operation(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    operation_key: str,
    expected_request_hash: str,
) -> UploadOperationOutcome:
    operation = conn.execute(
        select(schema.draft_operations).where(
            schema.draft_operations.c.actor_user_id == actor_id,
            schema.draft_operations.c.operation_key == operation_key,
        )
    ).first()
    if operation is None:
        return UploadOperationOutcome("absent")
    if (
        operation.draft_id != draft_id
        or operation.kind != "upload_reference"
        or operation.request_hash != expected_request_hash
        or operation.state != "committed"
        or not isinstance(operation.result, Mapping)
    ):
        return UploadOperationOutcome("uncertain")
    result = dict(operation.result)
    projected_reference = result.get("reference")
    reference_id = _upload_reference_id(actor_id, draft_id, operation_key)
    if (
        not isinstance(projected_reference, Mapping)
        or projected_reference.get("id") != reference_id
    ):
        return UploadOperationOutcome("uncertain")
    reference = conn.execute(
        select(schema.production_draft_references.c.id).where(
            schema.production_draft_references.c.id == reference_id,
            schema.production_draft_references.c.draft_id == draft_id,
            schema.production_draft_references.c.source_kind == "upload",
        )
    ).first()
    if reference is None:
        return UploadOperationOutcome("uncertain")
    membership = conn.execute(
        select(schema.project_members.c.id).where(
            schema.project_members.c.project_id == operation.project_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if membership is None:
        return UploadOperationOutcome("committed")
    return UploadOperationOutcome("committed", result)


def _execute_reference_operation(conn, **kwargs) -> dict[str, Any]:
    try:
        return execute_operation(conn, **kwargs)
    except (
        DraftImmutable,
        DraftNotFound,
        OperationConflict,
        ReferenceNotFound,
        ReferenceStorageError,
        ReferenceValidationError,
        RevisionConflict,
    ):
        raise
    except SQLAlchemyError:
        raise OperationConflict("reference operation could not be completed safely") from None


def _advance_revision(conn, *, actor_id: str, draft, expected_revision: int) -> int:
    result = conn.execute(
        schema.production_drafts.update()
        .where(
            schema.production_drafts.c.id == draft.id,
            schema.production_drafts.c.project_id == draft.project_id,
            schema.production_drafts.c.revision == expected_revision,
            schema.production_drafts.c.status == "editable",
        )
        .values(
            revision=schema.production_drafts.c.revision + 1,
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        latest = _get_draft(conn, actor_id=actor_id, draft_id=draft.id)
        if latest.status != "editable":
            raise DraftImmutable("draft is read-only")
        raise RevisionConflict({"revision": latest.revision})
    return expected_revision + 1


def _get_draft(conn, *, actor_id: str, draft_id: str):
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


def _reference_row(conn, *, draft_id: str, reference_id: str):
    row = conn.execute(
        select(schema.production_draft_references).where(
            schema.production_draft_references.c.id == reference_id,
            schema.production_draft_references.c.draft_id == draft_id,
        )
    ).first()
    if row is None:
        raise ReferenceNotFound("reference is unavailable")
    return row


def _upload_reference_id(actor_id: str, draft_id: str, operation_key: str) -> str:
    identity = f"{actor_id}\0{draft_id}\0{operation_key}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


__all__ = [
    "MAX_UPLOAD_BYTES",
    "ReferenceNotFound",
    "ReferenceStorageError",
    "ReferenceValidationError",
    "UploadOperationOutcome",
    "add_reference",
    "list_references",
    "reconcile_upload_operation",
    "remove_reference",
    "store_upload",
]
