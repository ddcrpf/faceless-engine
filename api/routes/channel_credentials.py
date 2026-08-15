from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select

from api.deps import require_auth
from engine import schema
from engine.credentials import CredentialService, CredentialUnavailable
from engine.db import tx
from engine.platforms.youtube import YouTubeClient, YouTubeCredentialError, YouTubeIdentityMismatch

router = APIRouter(dependencies=[require_auth])
log = logging.getLogger(__name__)


class YouTubeCredentialImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(min_length=1)
    client_secret: SecretStr
    refresh_token: SecretStr
    project_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    account_handle: str = ""
    scopes: list[str] = Field(default_factory=lambda: [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.readonly",
    ])


def _require_channel(channel_id: str) -> None:
    with tx() as conn:
        exists = conn.execute(
            select(schema.channels.c.id).where(schema.channels.c.id == channel_id)
        ).first()
    if exists is None:
        raise HTTPException(404, "channel not found")


def _status(channel_id: str) -> dict:
    value = CredentialService().credential_status(channel_id, "youtube")
    if value is None:
        raise HTTPException(404, "YouTube credential not found")
    return value


@router.get("/channels/{channel_id}/credentials/youtube")
def youtube_status(channel_id: str):
    _require_channel(channel_id)
    return _status(channel_id)


@router.post("/channels/{channel_id}/credentials/youtube/import")
def import_youtube(channel_id: str, request: YouTubeCredentialImport):
    _require_channel(channel_id)
    CredentialService().put_youtube(
        channel_id=channel_id, client_id=request.client_id,
        client_secret=request.client_secret.get_secret_value(),
        refresh_token=request.refresh_token.get_secret_value(),
        project_id=request.project_id, account_id=request.account_id,
        account_handle=request.account_handle, scopes=request.scopes,
    )
    return _status(channel_id)


@router.post("/channels/{channel_id}/credentials/youtube/verify")
def verify_youtube(channel_id: str):
    _require_channel(channel_id)
    try:
        YouTubeClient.for_channel(channel_id).verify_identity()
    except (CredentialUnavailable, YouTubeCredentialError, YouTubeIdentityMismatch) as exc:
        log.warning("youtube verification failed for %s: %s", channel_id, type(exc).__name__)
        raise HTTPException(409, "YouTube identity verification failed") from None
    return _status(channel_id)


@router.post("/channels/{channel_id}/credentials/youtube/revoke")
def revoke_youtube(channel_id: str):
    _require_channel(channel_id)
    try:
        CredentialService().revoke(channel_id, "youtube")
    except CredentialUnavailable:
        raise HTTPException(404, "YouTube credential not found") from None
    with tx() as conn:
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == channel_id).values(
                status="paused", active=False
            )
        )
    return _status(channel_id)
