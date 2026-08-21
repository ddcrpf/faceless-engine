"""Invitation-only Google authentication and signed internal-user sessions."""

from __future__ import annotations

import os
from typing import Annotated
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, TimestampSigner

from engine import authentication
from engine.authentication import (
    AuthConfigurationError,
    AuthenticationService,
    CurrentUser,
    IdentityNotAllowed,
    OAuthAttemptUnavailable,
    dev_current_user,
    is_local_environment,
    validate_dev_mode,
)

router = APIRouter()
_SESSION_MAX_AGE = 60 * 60 * 24 * 7
_SESSION_SALT = "private-beta-session:v1"


def _auth_mode() -> str:
    mode = os.environ.get("AUTH_MODE", "private_beta")
    if mode not in {"dev", "private_beta"}:
        raise AuthConfigurationError("AUTH_MODE must be dev or private_beta")
    return mode


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise AuthConfigurationError(f"{name} is required for private-beta authentication")
    return value


def _signer() -> TimestampSigner:
    return TimestampSigner(_required_env("SECRET_KEY"), salt=_SESSION_SALT)


def validate_auth_configuration() -> None:
    if _auth_mode() == "dev":
        validate_dev_mode()


def _set_session(response: Response, user_id: str) -> None:
    response.set_cookie(
        key="engine_session",
        value=_signer().sign(user_id).decode(),
        httponly=True,
        samesite="lax",
        secure=not is_local_environment(),
        max_age=_SESSION_MAX_AGE,
    )


def require_current_user(engine_session: str | None = Cookie(default=None)) -> CurrentUser:
    if _auth_mode() == "dev":
        return dev_current_user()
    if not engine_session:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        user_id = _signer().unsign(engine_session, max_age=_SESSION_MAX_AGE).decode()
        return AuthenticationService().current_user(user_id)
    except (BadSignature, SignatureExpired, IdentityNotAllowed, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired session") from exc


def require_auth(engine_session: str | None = Cookie(default=None)) -> None:
    """Legacy route guard retained until routes gain typed users in Task 5."""
    require_current_user(engine_session)


@router.get("/google/start")
def google_start():
    if _auth_mode() != "private_beta":
        raise HTTPException(status_code=404, detail="Google authentication is unavailable")
    redirect_uri = _required_env("GOOGLE_OAUTH_REDIRECT_URI")
    state = AuthenticationService().create_oauth_attempt(redirect_uri=redirect_uri)
    query = urlencode(
        {
            "client_id": _required_env("GOOGLE_OAUTH_CLIENT_ID"),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
        }
    )
    return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{query}")


@router.get("/google/callback")
def google_callback(state: str, code: str):
    if _auth_mode() != "private_beta":
        raise HTTPException(status_code=404, detail="Google authentication is unavailable")
    try:
        attempt = AuthenticationService().consume_oauth_attempt(state)
    except OAuthAttemptUnavailable as exc:
        raise HTTPException(status_code=400, detail="OAuth attempt is unavailable") from exc
    try:
        claims = authentication.verify_google_id_token(code, attempt["redirect_uri"])
        user = AuthenticationService().resolve_google_identity(claims)
    except (IdentityNotAllowed, KeyError) as exc:
        raise HTTPException(status_code=403, detail="Google account is not allowed") from exc
    except (AuthConfigurationError, requests.RequestException, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Google authentication failed") from exc
    response = RedirectResponse(url="/", status_code=303)
    _set_session(response, user.id)
    return response


@router.get("/me")
def me(user: Annotated[CurrentUser, Depends(require_current_user)]):
    return {"id": user.id, "email": user.email, "display_name": user.display_name}


@router.get("/logout")
def logout(response: Response):
    response.delete_cookie("engine_session")
    return {"ok": True
}
