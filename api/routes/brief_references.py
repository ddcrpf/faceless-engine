"""Authenticated, project-scoped production-draft reference operations."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.deps import CurrentUserDep, require_current_user
from engine import storage
from engine.briefs import references
from engine.briefs.operations import (
    DraftImmutable,
    DraftNotFound,
    OperationConflict,
    RevisionConflict,
)
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])

MAX_MULTIPART_BYTES = references.MAX_UPLOAD_BYTES + 256 * 1024
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=256),
]
IntendedUse = Literal[
    "inspiration_only",
    "creator_owned",
    "licensed",
    "public_domain",
    "rights_review_required",
]
RightsStatus = Literal["creator_declared", "licensed", "public_domain"]


class AddReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1, le=2_147_483_647)
    source_kind: Literal["description", "url"]
    source_value: str = Field(min_length=1, max_length=10_000)
    display_name: str | None = Field(default=None, max_length=255)
    intended_use: IntendedUse
    rights_status: RightsStatus | None = None
    attribution: str | None = Field(default=None, max_length=2_000)
    restrictions: str | None = Field(default=None, max_length=2_000)
    may_publish: bool | None = None

    @model_validator(mode="after")
    def bound_url(self):
        if self.source_kind == "url" and len(self.source_value) > 2_048:
            raise ValueError("reference URL is too long")
        return self


class RemoveReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1, le=2_147_483_647)


@router.get("/drafts/{draft_id}/references")
def list_references(user: CurrentUserDep, draft_id: str):
    """The references this draft actually holds, so a reload can show them."""
    try:
        with tx() as conn:
            return {
                "references": references.list_references(
                    conn, actor_id=user.id, draft_id=draft_id
                )
            }
    except Exception as exc:
        _raise_http(exc)


@router.post("/drafts/{draft_id}/references", status_code=201)
def add_reference(
    user: CurrentUserDep,
    draft_id: str,
    request: AddReferenceRequest,
    operation_key: IdempotencyKey,
):
    try:
        with tx() as conn:
            return references.add_reference(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                expected_revision=request.expected_revision,
                operation_key=operation_key,
                request=request.model_dump(exclude={"expected_revision"}),
            )
    except Exception as exc:
        _raise_http(exc)


@router.post("/drafts/{draft_id}/references/upload", status_code=201)
def upload_reference(
    http_request: Request,
    user: CurrentUserDep,
    draft_id: str,
    operation_key: IdempotencyKey,
    expected_revision: Annotated[int, Form(ge=1, le=2_147_483_647)],
    intended_use: Annotated[IntendedUse, Form()],
    file: Annotated[UploadFile, File()],
    display_name: Annotated[str | None, Form(max_length=255)] = None,
    rights_status: Annotated[RightsStatus | None, Form()] = None,
    attribution: Annotated[str | None, Form(max_length=2_000)] = None,
    restrictions: Annotated[str | None, Form(max_length=2_000)] = None,
    may_publish: Annotated[bool | None, Form()] = None,
):
    content_length = http_request.headers.get("content-length")
    if content_length is not None:
        try:
            request_bytes = int(content_length)
            if request_bytes < 0:
                raise HTTPException(422, "The upload size is invalid.")
            if request_bytes > MAX_MULTIPART_BYTES:
                raise HTTPException(422, "The uploaded file is too large.")
        except ValueError:
            raise HTTPException(422, "The upload size is invalid.") from None
    if file.filename is not None and len(file.filename) > 255:
        raise HTTPException(422, "The upload filename is too long.")
    uploaded_key = None
    operation_request_hash = None

    def upload(path, key):
        nonlocal uploaded_key
        uri = storage.upload(path, key)
        uploaded_key = key
        return uri

    def observe_operation_hash(request_hash):
        nonlocal operation_request_hash
        operation_request_hash = request_hash

    try:
        with tx() as conn:
            result = references.store_upload(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                expected_revision=expected_revision,
                operation_key=operation_key,
                stream=file.file,
                filename=file.filename,
                claimed_media_type=file.content_type,
                uploader=upload,
                operation_hash_observer=observe_operation_hash,
                request={
                    "display_name": display_name,
                    "intended_use": intended_use,
                    "rights_status": rights_status,
                    "attribution": attribution,
                    "restrictions": restrictions,
                    "may_publish": may_publish,
                },
            )
        return result
    except Exception as exc:
        if uploaded_key is not None:
            if operation_request_hash is None:
                raise _upload_outcome_uncertain() from None
            try:
                with tx() as conn:
                    outcome = references.reconcile_upload_operation(
                        conn,
                        actor_id=user.id,
                        draft_id=draft_id,
                        operation_key=operation_key,
                        expected_request_hash=operation_request_hash,
                    )
            except Exception:
                raise _upload_outcome_uncertain() from None
            if outcome.state == "committed":
                if outcome.result is None:
                    raise _upload_outcome_uncertain() from None
                return outcome.result
            if outcome.state == "uncertain":
                raise _upload_outcome_uncertain() from None
            try:
                storage.delete_key(uploaded_key)
            except Exception:
                raise HTTPException(409, "Upload cleanup requires operator attention.") from None
        _raise_http(exc)
    finally:
        file.file.close()


def _upload_outcome_uncertain() -> HTTPException:
    return HTTPException(
        409,
        "Upload outcome is being reconciled. Retry with the same operation key.",
    )


@router.delete("/drafts/{draft_id}/references/{reference_id}")
def remove_reference(
    user: CurrentUserDep,
    draft_id: str,
    reference_id: str,
    request: RemoveReferenceRequest,
    operation_key: IdempotencyKey,
):
    try:
        with tx() as conn:
            return references.remove_reference(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                reference_id=reference_id,
                expected_revision=request.expected_revision,
                operation_key=operation_key,
            )
    except Exception as exc:
        _raise_http(exc)


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, DraftNotFound):
        raise HTTPException(404, "Draft not found.") from None
    if isinstance(exc, references.ReferenceNotFound):
        raise HTTPException(404, "Reference not found.") from None
    if isinstance(exc, RevisionConflict):
        raise HTTPException(
            409,
            {
                "message": "Draft changed elsewhere.",
                "latest_revision": exc.latest["revision"],
            },
        ) from None
    if isinstance(exc, DraftImmutable):
        raise HTTPException(409, "This draft is read-only.") from None
    if isinstance(exc, OperationConflict):
        raise HTTPException(409, "This operation key is already in use.") from None
    if isinstance(exc, references.ReferenceValidationError):
        raise HTTPException(422, str(exc)) from None
    if isinstance(exc, references.ReferenceStorageError):
        raise HTTPException(409, "Upload could not be completed safely.") from None
    raise HTTPException(409, "The reference operation could not be completed safely.") from None
