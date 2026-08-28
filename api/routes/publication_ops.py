"""Secret-safe operator endpoints for ambiguous publications."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import publication_project_or_404, visible_channel_ids
from engine import schema
from engine.credential_crypto import load_cipher
from engine.credentials import CredentialUnavailable
from engine.db import tx
from engine.operator_reconciliation import run_operator_reconciliation
from engine.platforms.instagram import (
    InstagramClient,
    InstagramCredentialError,
    InstagramIdentityMismatch,
)
from engine.platforms.instagram_transport import InstagramAuthorizationFailed
from engine.platforms.youtube import (
    YouTubeClient,
    YouTubeCredentialError,
    YouTubeIdentityMismatch,
)
from engine.platforms.youtube_resumable import UploadOutcomeUnknown
from engine.publication_resolutions import abandon, resolve_remote, retry_with_risk
from engine.publications import OperationConflict
from engine.reconciliation import (
    DefinitelyAbsent,
    Found,
    Resumable,
    Unresolved,
)

router = APIRouter(dependencies=[require_current_user])


class RiskRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed_account_id: str = Field(min_length=1, max_length=200)
    confirmation: Literal["AUTHORIZE POSSIBLE DUPLICATE"]
    note: str = Field(min_length=1, max_length=2000)

    @field_validator("note")
    @classmethod
    def note_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("note must not be blank")
        return value


class AbandonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=2000)

    @field_validator("note")
    @classmethod
    def note_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("note must not be blank")
        return value


class ResolveFoundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform_video_id: str = Field(min_length=1, max_length=200)
    # Required only where the platform cannot prove the post came from this
    # operation. YouTube matches the operation marker; Instagram cannot, so the
    # operator's reasoning is the record.
    note: str = Field(default="", max_length=2000)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value else None


@router.get("/ops/publications/reconciliation")
def reconciliation_queue(user: CurrentUserDep):
    p = schema.publications
    c = schema.channels
    v = schema.videos
    t = schema.topics
    cc = schema.channel_credentials
    with tx() as conn:
        rows = conn.execute(
            select(
                p.c.id,
                p.c.channel_id,
                c.c.display_name.label("channel_name"),
                p.c.platform,
                t.c.title,
                p.c.operation_marker,
                p.c.ambiguity_code,
                p.c.upload_started_at,
                p.c.attempt_count,
                cc.c.metadata.label("credential_metadata"),
            )
            .select_from(
                p.join(c, p.c.channel_id == c.c.id)
                .join(v, p.c.video_id == v.c.id)
                .join(t, v.c.topic_id == t.c.id)
                .outerjoin(
                    cc,
                    (cc.c.channel_id == p.c.channel_id)
                    & (cc.c.platform == p.c.platform),
                )
            )
            .where(
                p.c.state == "reconciliation_required",
                p.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(p.c.upload_started_at, p.c.id)
        ).all()
    result = []
    for row in rows:
        metadata = row.credential_metadata or {}
        result.append(
            {
                "id": row.id,
                "channel_id": row.channel_id,
                "channel_name": row.channel_name,
                "platform": row.platform,
                "title": row.title,
                "marker_suffix": row.operation_marker[-8:],
                "safe_reason": row.ambiguity_code,
                "upload_started_at": _iso(row.upload_started_at),
                "attempt_count": row.attempt_count,
                "account_id": metadata.get("account_id"),
                "account_handle": metadata.get("account_handle"),
            }
        )
    return result


def _conflict(exc: OperationConflict):
    raise HTTPException(status_code=409, detail=str(exc)) from None


def _operation_context(user_id: str, publication_id: int):
    with tx() as conn:
        row = publication_project_or_404(
            conn, user_id=user_id, publication_id=publication_id
        )
    if row.state != "reconciliation_required":
        raise HTTPException(status_code=409, detail="publication is not awaiting reconciliation")
    return row


def _client(operation):
    """A verified client for the platform this operation actually targeted.

    Selecting YouTube unconditionally made every Instagram resolution fail with
    a message naming the wrong platform.
    """
    platform = operation.platform
    factory = (
        InstagramClient.for_channel
        if platform == "instagram"
        else YouTubeClient.for_channel
    )
    try:
        client = factory(operation.channel_id)
        client.verify_identity()
        return client
    except (
        CredentialUnavailable,
        YouTubeCredentialError,
        YouTubeIdentityMismatch,
        InstagramCredentialError,
        InstagramIdentityMismatch,
        InstagramAuthorizationFailed,
    ):
        raise HTTPException(
            status_code=409, detail=f"verified {platform} account is unavailable"
        ) from None


@router.post("/ops/publications/{publication_id}/reconcile")
def reconcile_publication(user: CurrentUserDep, publication_id: int):
    operation = _operation_context(user.id, publication_id)
    client = _client(operation)
    try:
        result = run_operator_reconciliation(
            publication_id, client=client, cipher=load_cipher()
        )
    except UploadOutcomeUnknown:
        raise HTTPException(
            status_code=409,
            detail=f"{operation.platform} reconciliation is unresolved",
        ) from None
    except OperationConflict as exc:
        _conflict(exc)
    if isinstance(result, Unresolved):
        return {"ok": True, "state": "reconciliation_required"}
    if isinstance(result, Resumable):
        return {"ok": True, "state": "uploading"}
    if isinstance(result, Found):
        return {"ok": True, "state": "live"}
    if isinstance(result, DefinitelyAbsent):
        # Not an error: the check answered the question. No post exists, the
        # hold is released, and the production retries on its own.
        return {"ok": True, "state": "failed"}
    raise HTTPException(
        status_code=409,
        detail=f"{operation.platform} reconciliation is unresolved",
    )


def _resolve_youtube_video(client, operation, request: ResolveFoundRequest):
    """YouTube can prove the video carries this operation's marker."""
    try:
        remote = client.find_upload_by_id(
            request.platform_video_id, operation.operation_marker
        )
    except UploadOutcomeUnknown:
        raise HTTPException(
            status_code=409, detail="youtube verification is unresolved"
        ) from None
    if remote is None:
        raise HTTPException(
            status_code=409,
            detail="video does not belong to the verified account and operation",
        )
    return (
        remote.platform_video_id,
        remote.url,
        "Operator supplied video verified against account and operation marker.",
    )


def _resolve_instagram_media(client, request: ResolveFoundRequest):
    """Instagram can only prove the account owns the media.

    There is no operation marker to match, so the operator's judgement is the
    link between this operation and that Reel. Their note is the record of it,
    and it is required rather than optional for exactly that reason.
    """
    if not request.note.strip():
        raise HTTPException(
            status_code=422,
            detail="a note is required: Instagram cannot prove this media came "
            "from this operation",
        )
    media = {str(item.get("id")): item for item in client.find_recent_media()}
    item = media.get(request.platform_video_id)
    if item is None:
        raise HTTPException(
            status_code=409,
            detail="media does not belong to the verified account",
        )
    media_id = str(item["id"])
    url = str(item.get("permalink") or f"https://www.instagram.com/reel/{media_id}/")
    return media_id, url, request.note.strip()


@router.post("/ops/publications/{publication_id}/resolve-found")
def resolve_found(user: CurrentUserDep, publication_id: int, request: ResolveFoundRequest):
    operation = _operation_context(user.id, publication_id)
    client = _client(operation)
    if operation.platform == "instagram":
        platform_video_id, url, note = _resolve_instagram_media(client, request)
    else:
        platform_video_id, url, note = _resolve_youtube_video(client, operation, request)
    try:
        with tx() as conn:
            resolve_remote(
                conn,
                publication_id,
                platform_video_id=platform_video_id,
                url=url,
                action="resolve_found",
                note=note,
            )
    except OperationConflict as exc:
        _conflict(exc)
    return {"ok": True, "state": "live"}


@router.post("/ops/publications/{publication_id}/retry-with-risk")
def authorize_retry(user: CurrentUserDep, publication_id: int, request: RiskRetryRequest):
    operation = _operation_context(user.id, publication_id)
    identity = _client(operation).verify_identity()
    if request.confirmed_account_id != identity.account_id:
        raise HTTPException(
            status_code=409,
            detail="confirmed account does not match the current verified account",
        )
    try:
        with tx() as conn:
            retry_with_risk(
                conn,
                publication_id,
                confirmed_account_id=request.confirmed_account_id,
                note=request.note.strip(),
            )
    except OperationConflict as exc:
        _conflict(exc)
    return {"ok": True, "state": "pending"}


@router.post("/ops/publications/{publication_id}/abandon")
def abandon_publication(user: CurrentUserDep, publication_id: int, request: AbandonRequest):
    try:
        with tx() as conn:
            publication_project_or_404(
                conn, user_id=user.id, publication_id=publication_id
            )
            abandon(conn, publication_id, note=request.note.strip())
    except OperationConflict as exc:
        _conflict(exc)
    return {"ok": True, "state": "removed"}
