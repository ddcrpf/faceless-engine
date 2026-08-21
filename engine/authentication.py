"""Private-beta Google identity and one-time OAuth attempt storage."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import secrets
import uuid
from dataclasses import dataclass

import requests
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from sqlalchemy import select

from engine import schema
from engine.credential_crypto import CredentialCipher, EncryptedPayload, load_cipher
from engine.db import is_postgres, tx
from engine.projects import accept_pending_invitations

_OAUTH_AAD = "private-beta-oauth:v1"
_OAUTH_TTL = dt.timedelta(minutes=10)
_LOCAL_ENVIRONMENTS = {"development", "local", "test"}


class OAuthAttemptUnavailable(RuntimeError):
    pass


class IdentityNotAllowed(RuntimeError):
    pass


class AuthConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class CurrentUser:
    id: str
    email: str
    display_name: str | None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _normalize_email(email: str) -> str:
    normalized = email.strip().lower()
    if not normalized:
        raise IdentityNotAllowed("Google identity does not include an email")
    return normalized


def is_local_environment() -> bool:
    return os.environ.get("ENVIRONMENT", "production").lower() in _LOCAL_ENVIRONMENTS


def validate_dev_mode() -> None:
    if is_postgres() or not is_local_environment():
        raise AuthConfigurationError("AUTH_MODE=dev is allowed only for local SQLite development")


def dev_current_user() -> CurrentUser:
    validate_dev_mode()
    with tx() as conn:
        user = conn.execute(
            select(schema.users).where(schema.users.c.id == "dev-user")
        ).first()
        if user is None:
            conn.execute(
                schema.users.insert().values(
                    id="dev-user",
                    email="dev-user@localhost",
                    display_name="Local development user",
                )
            )
            return CurrentUser(
                id="dev-user",
                email="dev-user@localhost",
                display_name="Local development user",
            )
    return CurrentUser(id=user.id, email=user.email, display_name=user.display_name)


def verify_google_id_token(code: str, redirect_uri: str) -> dict:
    """Exchange and verify a Google authorization code at the provider boundary."""
    client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    client_secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        raise AuthConfigurationError("Google OAuth credentials are not configured")
    response = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=10,
    )
    response.raise_for_status()
    token = response.json().get("id_token")
    if not isinstance(token, str):
        raise IdentityNotAllowed("Google response does not include an ID token")
    claims = id_token.verify_oauth2_token(token, Request(), client_id)
    if not isinstance(claims, dict) or claims.get("email_verified") is False:
        raise IdentityNotAllowed("Google identity is not verified")
    return claims


class AuthenticationService:
    def __init__(self, cipher: CredentialCipher | None = None):
        self.cipher = cipher or load_cipher()

    @staticmethod
    def _payload(row) -> EncryptedPayload:
        return EncryptedPayload(row.ciphertext, row.nonce, row.key_version)

    def create_oauth_attempt(self, *, redirect_uri: str) -> str:
        raw_state = secrets.token_urlsafe(32)
        attempt_id = str(uuid.uuid4())
        encrypted = self.cipher.encrypt(attempt_id, _OAUTH_AAD, {"redirect_uri": redirect_uri})
        now = _now()
        with tx() as conn:
            conn.execute(
                schema.auth_oauth_attempts.insert().values(
                    id=attempt_id,
                    state_hash=hashlib.sha256(raw_state.encode()).hexdigest(),
                    ciphertext=encrypted.ciphertext,
                    nonce=encrypted.nonce,
                    key_version=encrypted.key_version,
                    expires_at=now + _OAUTH_TTL,
                    created_at=now,
                )
            )
        return raw_state

    def consume_oauth_attempt(self, raw_state: str) -> dict:
        state_hash = hashlib.sha256(raw_state.encode()).hexdigest()
        now = _now()
        with tx() as conn:
            result = conn.execute(
                schema.auth_oauth_attempts.update()
                .where(
                    schema.auth_oauth_attempts.c.state_hash == state_hash,
                    schema.auth_oauth_attempts.c.consumed_at.is_(None),
                    schema.auth_oauth_attempts.c.expires_at > now,
                )
                .values(consumed_at=now)
            )
            if result.rowcount != 1:
                raise OAuthAttemptUnavailable("OAuth attempt is unavailable")
            attempt = conn.execute(
                select(schema.auth_oauth_attempts).where(
                    schema.auth_oauth_attempts.c.state_hash == state_hash
                )
            ).one()
        return self.cipher.decrypt(attempt.id, _OAUTH_AAD, self._payload(attempt))

    def resolve_google_identity(self, claims: dict) -> CurrentUser:
        subject = claims.get("sub")
        email_value = claims.get("email")
        if (
            not isinstance(subject, str)
            or not subject
            or not isinstance(email_value, str)
            or claims.get("email_verified") is not True
        ):
            raise IdentityNotAllowed("Google identity is incomplete")
        email = _normalize_email(email_value)
        display_name = claims.get("name")
        if not isinstance(display_name, str):
            display_name = None
        now = _now()

        with tx() as conn:
            user = conn.execute(
                select(schema.users).where(schema.users.c.email == email)
            ).first()
            allowed_invitation = conn.execute(
                select(schema.project_invitations.c.id).where(
                    schema.project_invitations.c.email == email,
                    schema.project_invitations.c.state == "pending",
                    schema.project_invitations.c.expires_at > now,
                )
            ).first()
            if user is None and allowed_invitation is None:
                raise IdentityNotAllowed("Google email is not invited")
            if user is not None and user.disabled_at is not None:
                raise IdentityNotAllowed("user is disabled")
            if user is not None and user.google_subject not in (None, subject):
                raise IdentityNotAllowed("Google subject does not match this user")
            if user is None:
                user_id = str(uuid.uuid4())
                conn.execute(
                    schema.users.insert().values(
                        id=user_id,
                        email=email,
                        google_subject=subject,
                        display_name=display_name,
                        created_at=now,
                        last_login_at=now,
                    )
                )
            else:
                user_id = user.id
                conn.execute(
                    schema.users.update()
                    .where(schema.users.c.id == user_id)
                    .values(
                        google_subject=subject,
                        display_name=user.display_name or display_name,
                        last_login_at=now,
                    )
                )

        accept_pending_invitations(user_id=user_id, email=email)
        return CurrentUser(id=user_id, email=email, display_name=display_name or None)

    def current_user(self, user_id: str) -> CurrentUser:
        with tx() as conn:
            user = conn.execute(
                select(schema.users).where(
                    schema.users.c.id == user_id,
                    schema.users.c.disabled_at.is_(None),
                )
            ).first()
        if user is None:
            raise IdentityNotAllowed("session user is unavailable")
        return CurrentUser(id=user.id, email=user.email, display_name=user.display_name)
