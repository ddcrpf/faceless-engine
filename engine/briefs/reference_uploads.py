"""Streaming, object-storage, and compensation logic for reference uploads."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO

from engine import schema, storage
from engine.briefs import references as service
from engine.briefs.operations import canonical_operation_hash
from engine.briefs.reference_contracts import validated_upload
from engine.briefs.reference_media import (
    UnsupportedReferenceMedia,
    detect_reference_media,
    validate_claimed_media_type,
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
    uploader: Callable[[Path, str], str] | None,
    deleter: Callable[[str], None] | None,
    key_deleter: Callable[[str], None] | None,
    maximum_bytes: int,
    chunk_bytes: int,
    operation_hash_observer: Callable[[str], None] | None,
) -> dict[str, Any]:
    uploader = uploader or storage.upload
    deleter = deleter or storage.delete
    key_deleter = key_deleter or storage.delete_key
    current = service._get_draft(conn, actor_id=actor_id, draft_id=draft_id)
    metadata, rights = validated_upload(
        request, filename=filename, claimed_media_type=claimed_media_type
    )
    uploaded_uri: str | None = None

    with tempfile.NamedTemporaryFile(prefix="draft-reference-", suffix=".upload") as temp:
        digest = hashlib.sha256()
        total = 0
        while chunk := stream.read(chunk_bytes):
            if not isinstance(chunk, bytes):
                raise service.ReferenceValidationError("The uploaded file could not be read.")
            total += len(chunk)
            if total > maximum_bytes:
                raise service.ReferenceValidationError("The uploaded file is too large.")
            digest.update(chunk)
            temp.write(chunk)
        if total == 0:
            raise service.ReferenceValidationError("The uploaded file is empty.")
        temp.flush()
        path = Path(temp.name)
        try:
            media_type = detect_reference_media(path.read_bytes())
            validate_claimed_media_type(claimed_media_type, media_type)
        except UnsupportedReferenceMedia:
            raise service.ReferenceValidationError(
                "The uploaded file type is not allowed."
            ) from None
        operation_body = {
            **dict(request),
            "content_sha256": digest.hexdigest(),
            "media_type": media_type,
        }
        operation_request_hash = canonical_operation_hash(
            actor_id=actor_id,
            project_id=current.project_id,
            kind="upload_reference",
            draft_id=draft_id,
            expected_revision=expected_revision,
            body=operation_body,
        )
        if operation_hash_observer is not None:
            operation_hash_observer(operation_request_hash)
        reference_id = service._upload_reference_id(actor_id, draft_id, operation_key)
        storage_key = f"drafts/{draft_id}/references/{reference_id}"

        def mutate() -> tuple[str, dict[str, Any]]:
            nonlocal uploaded_uri
            revision = service._advance_revision(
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
                    raise service.ReferenceStorageError(
                        "Upload could not be completed safely."
                    ) from None
                if not isinstance(uploaded_uri, str) or not uploaded_uri:
                    raise service.ReferenceStorageError("Upload could not be completed safely.")
                now = service._now()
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
                row = service._reference_row(conn, draft_id=draft_id, reference_id=reference_id)
                result = {
                    "reference": service.project_reference(row),
                    "draft_revision": revision,
                }
                return draft_id, result
            except Exception:
                if uploaded_uri is not None:
                    _compensate_upload(deleter, uploaded_uri)
                    uploaded_uri = None
                raise

        try:
            return service._execute_reference_operation(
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


def _compensate_upload(deleter: Callable[[str], None], uri: str) -> None:
    try:
        deleter(uri)
    except Exception as exc:
        raise service.ReferenceStorageError("Upload cleanup requires operator attention.") from exc


__all__ = ["store_upload"]
