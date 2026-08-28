"""Rights-aware, revision-safe production-draft references."""

from __future__ import annotations

import datetime as dt
import hashlib
import tempfile
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema, storage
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
    validated_upload,
)
from engine.briefs.reference_media import (
    UnsupportedReferenceMedia,
    detect_reference_media,
    validate_claimed_media_type,
)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024

class ReferenceNotFound(RuntimeError):
    pass


class ReferenceStorageError(RuntimeError):
    pass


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
) -> dict[str, Any]:
    uploader = uploader or storage.upload
    deleter = deleter or storage.delete
    key_deleter = key_deleter or storage.delete_key
    current = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
    metadata, rights = validated_upload(
        request, filename=filename, claimed_media_type=claimed_media_type
    )
    uploaded_uri: str | None = None

    with tempfile.NamedTemporaryFile(prefix="draft-reference-", suffix=".upload") as temp:
        digest = hashlib.sha256()
        total = 0
        while chunk := stream.read(UPLOAD_CHUNK_BYTES):
            if not isinstance(chunk, bytes):
                raise ReferenceValidationError("The uploaded file could not be read.")
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise ReferenceValidationError("The uploaded file is too large.")
            digest.update(chunk)
            temp.write(chunk)
        if total == 0:
            raise ReferenceValidationError("The uploaded file is empty.")
        temp.flush()
        path = Path(temp.name)
        try:
            media_type = detect_reference_media(path.read_bytes())
            validate_claimed_media_type(claimed_media_type, media_type)
        except UnsupportedReferenceMedia:
            raise ReferenceValidationError("The uploaded file type is not allowed.") from None
        operation_body = {
            **dict(request),
            "content_sha256": digest.hexdigest(),
            "media_type": media_type,
        }
        reference_id = _upload_reference_id(actor_id, draft_id, operation_key)
        storage_key = f"drafts/{draft_id}/references/{reference_id}"

        def mutate() -> tuple[str, dict[str, Any]]:
            nonlocal uploaded_uri
            revision = _advance_revision(
                conn,
                actor_id=actor_id,
                draft=current,
                expected_revision=expected_revision,
            )
            try:
                try:
                    uploaded_uri = uploader(path, storage_key)
                except Exception:
                    _compensate_upload(key_deleter, storage_key)
                    raise ReferenceStorageError(
                        "Upload could not be completed safely."
                    ) from None
                if not isinstance(uploaded_uri, str) or not uploaded_uri:
                    raise ReferenceStorageError("Upload could not be completed safely.")
                now = _now()
                conn.execute(
                    schema.production_draft_references.insert().values(
                        id=reference_id,
                        draft_id=draft_id,
                        source_kind="upload",
                        source_value=None,
                        storage_uri=uploaded_uri,
                        media_type=media_type,
                        created_at=now,
                        updated_at=now,
                        **metadata,
                        **rights,
                    )
                )
                row = _reference_row(
                    conn, draft_id=draft_id, reference_id=reference_id
                )
                result = {
                    "reference": project_reference(row),
                    "draft_revision": revision,
                }
                return draft_id, result
            except Exception:
                if uploaded_uri is not None:
                    _compensate_upload(deleter, uploaded_uri)
                    uploaded_uri = None
                raise

        try:
            return _execute_reference_operation(
                conn,
                actor_id=actor_id,
                project_id=current.project_id,
                operation_key=operation_key,
                kind="upload_reference",
                draft_id=draft_id,
                expected_revision=expected_revision,
                body=operation_body,
                mutate=mutate,
            )
        except Exception:
            if uploaded_uri is not None:
                _compensate_upload(deleter, uploaded_uri)
            raise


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


def _compensate_upload(deleter: Callable[[str], None], uri: str) -> None:
    try:
        deleter(uri)
    except Exception as exc:
        raise ReferenceStorageError("Upload cleanup requires operator attention.") from exc


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


__all__ = [
    "MAX_UPLOAD_BYTES",
    "ReferenceNotFound",
    "ReferenceStorageError",
    "ReferenceValidationError",
    "add_reference",
    "remove_reference",
    "store_upload",
]
