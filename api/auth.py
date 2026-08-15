"""Authentication via signed httpOnly cookie.

DASHBOARD_PASSWORD not set → dev mode, all requests pass through.
DASHBOARD_PASSWORD set → POST /api/auth/login must succeed first.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, Cookie, HTTPException, Response
from itsdangerous import BadSignature, SignatureExpired, TimestampSigner
from pydantic import BaseModel

router = APIRouter()


def _signer() -> TimestampSigner:
    secret = os.environ.get("SECRET_KEY", "dev-secret")
    return TimestampSigner(secret)


def _password() -> str:
    return os.environ.get("DASHBOARD_PASSWORD", "")


class LoginBody(BaseModel):
    password: str


@router.post("/login")
def login(body: LoginBody, response: Response):
    pw = _password()
    if pw and body.password != pw:
        raise HTTPException(status_code=401, detail="Wrong password")
    token = _signer().sign("authenticated").decode()
    response.set_cookie(
        key="engine_session",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,  # 7 days
    )
    return {"ok": True}


@router.get("/logout")
def logout(response: Response):
    response.delete_cookie("engine_session")
    return {"ok": True}


def require_auth(engine_session: str | None = Cookie(default=None)) -> None:
    """FastAPI dependency. Passes through in dev mode (no DASHBOARD_PASSWORD set)."""
    if not _password():
        return
    if not engine_session:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        _signer().unsign(engine_session, max_age=60 * 60 * 24 * 7)
    except (BadSignature, SignatureExpired) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired session") from exc
