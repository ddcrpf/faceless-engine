from __future__ import annotations

import datetime as dt
import logging
import os
from urllib.parse import urlencode, urlparse

import requests
from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from api.deps import CurrentUserDep, require_current_user
from api.project_access import channel_project_or_404
from engine import schema
from engine.credentials import (
    CredentialService,
    CredentialUnavailable,
    OAuthAttemptUnavailable,
)
from engine.db import tx
from engine.platforms.instagram import (
    InstagramClient,
    InstagramCredentialError,
    InstagramIdentityMismatch,
)
from engine.platforms.instagram_transport import InstagramAuthorizationFailed
from engine.platforms.youtube import YouTubeClient, YouTubeCredentialError, YouTubeIdentityMismatch
from engine.spend import DryRunViolation

router = APIRouter(dependencies=[require_current_user])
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


class YouTubeOAuthStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(min_length=1)
    client_secret: SecretStr
    project_id: str = Field(min_length=1)
    scopes: list[str] = Field(default_factory=lambda: [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.readonly",
    ])


class InstagramCredentialImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_token: SecretStr
    account_id: str = Field(min_length=1)
    account_handle: str = ""
    expires_at: dt.datetime
    scopes: list[str] = Field(default_factory=lambda: [
        "instagram_business_basic",
        "instagram_business_content_publish",
    ])


def _redirect_uri() -> str:
    value = os.environ.get("YOUTUBE_OAUTH_REDIRECT_URI", "")
    parsed = urlparse(value)
    is_local = parsed.hostname in {"localhost", "127.0.0.1"}
    if not value or (parsed.scheme != "https" and not is_local):
        raise HTTPException(503, "YouTube OAuth redirect URI is not safely configured")
    return value


def _exchange_youtube_code(configuration: dict, code: str) -> str:
    try:
        response = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": configuration["client_id"],
                "client_secret": configuration["client_secret"],
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": configuration["redirect_uri"],
            },
            timeout=30,
        )
        response.raise_for_status()
        refresh_token = response.json().get("refresh_token")
    except Exception:  # noqa: BLE001 - provider response may contain request data
        raise CredentialUnavailable("YouTube token exchange failed") from None
    if not refresh_token:
        raise CredentialUnavailable("YouTube token exchange returned no refresh token")
    return str(refresh_token)


def _youtube_identity(configuration: dict, refresh_token: str) -> tuple[str, str]:
    from engine.credentials import YouTubeCredential
    from engine.platforms.youtube import GoogleYouTubeTransport

    credential = YouTubeCredential(
        client_id=configuration["client_id"],
        client_secret=configuration["client_secret"],
        refresh_token=refresh_token,
        project_id=configuration["project_id"],
        account_id="", account_handle="", scopes=tuple(configuration["scopes"]),
    )
    raw = GoogleYouTubeTransport(credential).mine_identity()
    account_id = str(raw.get("id", ""))
    if not account_id:
        raise CredentialUnavailable("YouTube identity was unavailable")
    return account_id, str(raw.get("handle", ""))


def _require_channel(user_id: str, channel_id: str) -> None:
    with tx() as conn:
        channel_project_or_404(conn, user_id=user_id, channel_id=channel_id)


def _status(channel_id: str, platform: str = "youtube") -> dict:
    value = CredentialService().credential_status(channel_id, platform)
    if value is None:
        raise HTTPException(404, f"{platform.title()} credential not found")
    return value


def _put_instagram(channel_id: str, request: InstagramCredentialImport) -> None:
    CredentialService().put_instagram(
        channel_id=channel_id,
        access_token=request.access_token.get_secret_value(),
        account_id=request.account_id,
        account_handle=request.account_handle,
        scopes=request.scopes,
        expires_at=request.expires_at,
    )


def _verify_instagram(channel_id: str) -> None:
    """Verify through the client, exactly as the YouTube route does.

    Reaching into the credential service to decrypt in a route duplicates the
    seam and puts ciphertext handling somewhere it does not belong.
    """
    try:
        InstagramClient.for_channel(channel_id).verify_identity()
    except (InstagramIdentityMismatch, InstagramCredentialError) as exc:
        raise CredentialUnavailable("Instagram identity verification failed") from exc
    except InstagramAuthorizationFailed as exc:
        raise CredentialUnavailable("Instagram token does not grant this account") from exc



@router.get("/channels/{channel_id}/credentials/youtube")
def youtube_status(user: CurrentUserDep, channel_id: str):
    _require_channel(user.id, channel_id)
    return _status(channel_id)


@router.get("/channels/{channel_id}/credentials/instagram")
def instagram_status(user: CurrentUserDep, channel_id: str):
    _require_channel(user.id, channel_id)
    return _status(channel_id, "instagram")


@router.post("/channels/{channel_id}/credentials/youtube/import")
def import_youtube(user: CurrentUserDep, channel_id: str, request: YouTubeCredentialImport):
    _require_channel(user.id, channel_id)
    CredentialService().put_youtube(
        channel_id=channel_id, client_id=request.client_id,
        client_secret=request.client_secret.get_secret_value(),
        refresh_token=request.refresh_token.get_secret_value(),
        project_id=request.project_id, account_id=request.account_id,
        account_handle=request.account_handle, scopes=request.scopes,
    )
    return _status(channel_id)


@router.post("/channels/{channel_id}/credentials/instagram/import")
def import_instagram(user: CurrentUserDep, channel_id: str, request: InstagramCredentialImport):
    _require_channel(user.id, channel_id)
    _put_instagram(channel_id, request)
    return _status(channel_id, "instagram")


@router.post("/channels/{channel_id}/credentials/youtube/oauth/start")
def start_youtube_oauth(user: CurrentUserDep, channel_id: str, request: YouTubeOAuthStart):
    _require_channel(user.id, channel_id)
    redirect_uri = _redirect_uri()
    configuration = {
        "client_id": request.client_id,
        "client_secret": request.client_secret.get_secret_value(),
        "project_id": request.project_id,
        "scopes": request.scopes,
        "redirect_uri": redirect_uri,
    }
    _, raw_state = CredentialService().create_youtube_attempt(channel_id, configuration)
    query = urlencode({
        "client_id": request.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(request.scopes),
        "access_type": "offline",
        "prompt": "consent",
        "state": raw_state,
    })
    return {"authorization_url": f"https://accounts.google.com/o/oauth2/v2/auth?{query}"}


@router.get("/channels/{channel_id}/credentials/youtube/oauth/callback")
def youtube_oauth_callback(user: CurrentUserDep, channel_id: str, state: str, code: str):
    _require_channel(user.id, channel_id)
    service = CredentialService()
    try:
        configuration = service.consume_youtube_attempt(channel_id, state)
        refresh_token = _exchange_youtube_code(configuration, code)
        account_id, account_handle = _youtube_identity(configuration, refresh_token)
        service.put_youtube(
            channel_id=channel_id, client_id=configuration["client_id"],
            client_secret=configuration["client_secret"], refresh_token=refresh_token,
            project_id=configuration["project_id"], account_id=account_id,
            account_handle=account_handle, scopes=configuration["scopes"],
        )
        service.mark_verified(
            channel_id, "youtube", account_id=account_id,
            account_handle=account_handle, scopes=configuration["scopes"],
        )
    except OAuthAttemptUnavailable:
        raise HTTPException(400, "OAuth connection attempt is invalid or expired") from None
    except (CredentialUnavailable, YouTubeCredentialError) as exc:
        log.warning("youtube OAuth callback failed for %s: %s", channel_id, type(exc).__name__)
        raise HTTPException(409, "YouTube connection failed") from None
    return RedirectResponse(
        url=f"/channels?youtube=connected&channel={channel_id}", status_code=303
    )


@router.post("/channels/{channel_id}/credentials/youtube/verify")
def verify_youtube(user: CurrentUserDep, channel_id: str):
    _require_channel(user.id, channel_id)
    try:
        YouTubeClient.for_channel(channel_id).verify_identity()
    except DryRunViolation as exc:
        # Dry-run is the safe default everywhere but production. Refusing to
        # spend is expected behaviour, not a server fault.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (CredentialUnavailable, YouTubeCredentialError, YouTubeIdentityMismatch) as exc:
        log.warning("youtube verification failed for %s: %s", channel_id, type(exc).__name__)
        raise HTTPException(409, "YouTube identity verification failed") from None
    return _status(channel_id)


@router.post("/channels/{channel_id}/credentials/instagram/verify")
def verify_instagram(user: CurrentUserDep, channel_id: str):
    _require_channel(user.id, channel_id)
    try:
        _verify_instagram(channel_id)
    except DryRunViolation as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CredentialUnavailable as exc:
        log.warning("instagram verification failed for %s: %s", channel_id, type(exc).__name__)
        raise HTTPException(409, "Instagram identity verification failed") from None
    return _status(channel_id, "instagram")


@router.post("/channels/{channel_id}/credentials/youtube/revoke")
def revoke_youtube(user: CurrentUserDep, channel_id: str):
    _require_channel(user.id, channel_id)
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


@router.post("/channels/{channel_id}/credentials/instagram/revoke")
def revoke_instagram(user: CurrentUserDep, channel_id: str):
    _require_channel(user.id, channel_id)
    try:
        CredentialService().revoke(channel_id, "instagram")
    except CredentialUnavailable:
        raise HTTPException(404, "Instagram credential not found") from None
    with tx() as conn:
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == channel_id).values(
                status="paused", active=False
            )
        )
    return _status(channel_id, "instagram")
