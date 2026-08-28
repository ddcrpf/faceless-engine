"""Channel-scoped credential lifecycle without plaintext persistence."""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import uuid
from contextlib import nullcontext
from dataclasses import dataclass

from sqlalchemy import select

from engine import schema
from engine.credential_crypto import (
    CredentialCipher,
    EncryptedPayload,
    load_cipher,
)
from engine.db import tx
from engine.publication_sessions import rotate_active_sessions


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(value):
    return value.isoformat() if value is not None else None


def _sync_project_connection(conn, *, channel_id: str, platform: str) -> None:
    """Mirror the credential's safe identity fields onto its backing project."""
    channel = conn.execute(
        select(schema.channels.c.project_id).where(schema.channels.c.id == channel_id)
    ).first()
    if channel is None or channel.project_id is None:
        return
    credential = conn.execute(
        select(schema.channel_credentials).where(
            schema.channel_credentials.c.channel_id == channel_id,
            schema.channel_credentials.c.platform == platform,
        )
    ).one()
    credential_metadata = dict(credential.metadata or {})
    metadata = {}
    if credential.expires_at is not None:
        metadata["expires_at"] = _iso(credential.expires_at)
    values = {
        "external_account_id": credential_metadata.get("account_id"),
        "handle": credential_metadata.get("account_handle") or None,
        "status": credential.status,
        "capabilities": list(credential.scopes or []),
        "metadata": metadata,
        "verified_at": credential.verified_at,
        "updated_at": _now(),
    }
    existing = conn.execute(
        select(schema.project_connections.c.id).where(
            schema.project_connections.c.project_id == channel.project_id,
            schema.project_connections.c.platform == platform,
        )
    ).first()
    if existing is None:
        conn.execute(
            schema.project_connections.insert().values(
                id=str(uuid.uuid4()),
                project_id=channel.project_id,
                platform=platform,
                created_at=_now(),
                **values,
            )
        )
        return
    conn.execute(
        schema.project_connections.update()
        .where(schema.project_connections.c.id == existing.id)
        .values(**values)
    )


def project_connection_summaries(conn, project_ids) -> dict[str, dict]:
    """Return a non-secret connection summary for each requested project.

    Credential imports predate the projection table. Reading the credential's
    safe metadata keeps existing connected accounts visible while later
    lifecycle operations populate the projection permanently.
    """
    ids = list(project_ids)
    if not ids:
        return {}
    rows = conn.execute(
        select(schema.project_connections).where(
            schema.project_connections.c.project_id.in_(ids)
        )
    ).all()
    summaries: dict[str, dict] = {}
    for row in rows:
        metadata = dict(row.metadata or {})
        summaries[row.project_id] = {
            "platform": row.platform,
            "status": row.status,
            "account_id": row.external_account_id,
            "account_handle": row.handle,
            "verified_at": _iso(row.verified_at),
            "expires_at": metadata.get("expires_at"),
        }
    credential_rows = conn.execute(
        select(schema.channels.c.project_id, schema.channel_credentials)
        .select_from(
            schema.channels.join(
                schema.channel_credentials,
                schema.channel_credentials.c.channel_id == schema.channels.c.id,
            )
        )
        .where(schema.channels.c.project_id.in_(ids))
        .order_by(schema.channel_credentials.c.updated_at.desc())
    ).all()
    for row in credential_rows:
        if row.project_id in summaries:
            continue
        metadata = dict(row.metadata or {})
        summaries[row.project_id] = {
            "platform": row.platform,
            "status": row.status,
            "account_id": metadata.get("account_id"),
            "account_handle": metadata.get("account_handle") or None,
            "verified_at": _iso(row.verified_at),
            "expires_at": _iso(row.expires_at),
        }
    return summaries


@dataclass(frozen=True)
class YouTubeCredential:
    client_id: str
    client_secret: str
    refresh_token: str
    project_id: str
    account_id: str
    account_handle: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class InstagramCredential:
    """A long-lived Meta token bound to one Instagram Business account.

    Unlike YouTube there is no refresh-token exchange: the token itself is the
    credential and it expires at 60 days, which is why `expires_at` on the row
    matters more here than it does for YouTube.
    """

    access_token: str
    account_id: str
    account_handle: str
    page_id: str
    scopes: tuple[str, ...]


class CredentialUnavailable(RuntimeError):
    pass


class OAuthAttemptUnavailable(RuntimeError):
    pass


class CredentialService:
    def __init__(self, cipher: CredentialCipher | None = None):
        self.cipher = cipher or load_cipher()

    def put_youtube(
        self,
        *,
        channel_id: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        project_id: str,
        account_id: str,
        account_handle: str = "",
        scopes: list[str] | None = None,
        conn=None,
    ) -> None:
        scopes = list(scopes or [])
        encrypted = self.cipher.encrypt(
            channel_id,
            "youtube",
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
            },
        )
        metadata = {
            "project_id": project_id,
            "account_id": account_id,
            "account_handle": account_handle,
        }
        context = nullcontext(conn) if conn is not None else tx()
        with context as connection:
            existing = connection.execute(
                select(schema.channel_credentials.c.id).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == "youtube",
                )
            ).first()
            values = {
                "ciphertext": encrypted.ciphertext,
                "nonce": encrypted.nonce,
                "key_version": encrypted.key_version,
                "metadata": metadata,
                "status": "connected",
                "scopes": scopes,
                "last_error": None,
                "revoked_at": None,
                "updated_at": _now(),
            }
            if existing:
                connection.execute(
                    schema.channel_credentials.update()
                    .where(schema.channel_credentials.c.id == existing.id)
                    .values(**values)
                )
            else:
                connection.execute(
                    schema.channel_credentials.insert().values(
                        channel_id=channel_id,
                        platform="youtube",
                        created_at=_now(),
                        **values,
                    )
                )
            _sync_project_connection(connection, channel_id=channel_id, platform="youtube")

    def put_instagram(
        self,
        *,
        channel_id: str,
        access_token: str,
        account_id: str,
        account_handle: str = "",
        page_id: str = "",
        scopes: list[str] | None = None,
        expires_at=None,
        conn=None,
    ) -> None:
        scopes = list(
            scopes or ["instagram_business_basic", "instagram_business_content_publish"]
        )
        encrypted = self.cipher.encrypt(
            channel_id, "instagram", {"access_token": access_token}
        )
        metadata = {
            "account_id": account_id,
            "account_handle": account_handle,
            "page_id": page_id,
        }
        context = nullcontext(conn) if conn is not None else tx()
        with context as connection:
            existing = connection.execute(
                select(schema.channel_credentials.c.id).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == "instagram",
                )
            ).first()
            values = {
                "ciphertext": encrypted.ciphertext,
                "nonce": encrypted.nonce,
                "key_version": encrypted.key_version,
                "metadata": metadata,
                "status": "connected",
                "scopes": scopes,
                "expires_at": expires_at,
                "last_error": None,
                "revoked_at": None,
                "updated_at": _now(),
            }
            if existing:
                connection.execute(
                    schema.channel_credentials.update()
                    .where(schema.channel_credentials.c.id == existing.id)
                    .values(**values)
                )
            else:
                connection.execute(
                    schema.channel_credentials.insert().values(
                        channel_id=channel_id,
                        platform="instagram",
                        created_at=_now(),
                        **values,
                    )
                )
            _sync_project_connection(connection, channel_id=channel_id, platform="instagram")

    def get_instagram(self, channel_id: str) -> InstagramCredential:
        with tx() as conn:
            row = conn.execute(
                select(schema.channel_credentials).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == "instagram",
                )
            ).first()
        if row is None:
            raise CredentialUnavailable("instagram credential is missing")
        if row.status != "connected":
            raise CredentialUnavailable(f"instagram credential is {row.status}")
        payload = self.cipher.decrypt(channel_id, "instagram", self._payload(row))
        metadata = row._mapping["metadata"] or {}
        try:
            return InstagramCredential(
                access_token=payload["access_token"],
                account_id=metadata["account_id"],
                account_handle=metadata.get("account_handle", ""),
                page_id=metadata.get("page_id", ""),
                scopes=tuple(row.scopes or []),
            )
        except (KeyError, TypeError) as exc:
            raise CredentialUnavailable("instagram credential payload is invalid") from exc

    @staticmethod
    def _payload(row) -> EncryptedPayload:
        return EncryptedPayload(row.ciphertext, row.nonce, row.key_version)

    def get_youtube(self, channel_id: str) -> YouTubeCredential:
        with tx() as conn:
            row = conn.execute(
                select(schema.channel_credentials).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == "youtube",
                )
            ).first()
        if row is None:
            raise CredentialUnavailable("youtube credential is missing")
        if row.status != "connected":
            raise CredentialUnavailable(f"youtube credential is {row.status}")
        payload = self.cipher.decrypt(channel_id, "youtube", self._payload(row))
        metadata = row._mapping["metadata"] or {}
        try:
            return YouTubeCredential(
                client_id=payload["client_id"],
                client_secret=payload["client_secret"],
                refresh_token=payload["refresh_token"],
                project_id=metadata["project_id"],
                account_id=metadata["account_id"],
                account_handle=metadata.get("account_handle", ""),
                scopes=tuple(row.scopes or []),
            )
        except (KeyError, TypeError) as exc:
            raise CredentialUnavailable("youtube credential payload is invalid") from exc

    def credential_status(self, channel_id: str, platform: str) -> dict | None:
        with tx() as conn:
            row = conn.execute(
                select(schema.channel_credentials).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == platform,
                )
            ).first()
        if row is None:
            return None
        metadata = row._mapping["metadata"] or {}
        # Identity and health only, per invariant 7. Deliberately absent:
        # `project_id` is the Google Cloud project behind the OAuth app, `scopes`
        # are OAuth scope URLs, and `last_error` is raw provider text. None of
        # the three describe the creator's account, and all three are developer
        # infrastructure. Operators read them in logs.
        return {
            "platform": platform,
            "status": row.status,
            "account_id": metadata.get("account_id"),
            "account_handle": metadata.get("account_handle"),
            "verified_at": _iso(row.verified_at),
            "refreshed_at": _iso(row.refreshed_at),
            "expires_at": _iso(row.expires_at),
            "revoked_at": _iso(row.revoked_at),
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    def mark_verified(
        self,
        channel_id: str,
        platform: str,
        *,
        account_id: str,
        account_handle: str,
        scopes: list[str],
    ) -> None:
        with tx() as conn:
            row = conn.execute(
                select(schema.channel_credentials).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == platform,
                )
            ).one()
            metadata = dict(row._mapping["metadata"] or {})
            metadata |= {"account_id": account_id, "account_handle": account_handle}
            conn.execute(
                schema.channel_credentials.update()
                .where(schema.channel_credentials.c.id == row.id)
                .values(
                    metadata=metadata,
                    scopes=list(scopes),
                    status="connected",
                    verified_at=_now(),
                    last_error=None,
                    updated_at=_now(),
                )
            )
            _sync_project_connection(conn, channel_id=channel_id, platform=platform)

    def mark_error(self, channel_id: str, platform: str, error: str) -> None:
        with tx() as conn:
            conn.execute(
                schema.channel_credentials.update()
                .where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == platform,
                )
                .values(status="error", last_error=error[:500], updated_at=_now())
            )
            _sync_project_connection(conn, channel_id=channel_id, platform=platform)

    def revoke(self, channel_id: str, platform: str) -> None:
        with tx() as conn:
            result = conn.execute(
                schema.channel_credentials.update()
                .where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == platform,
                )
                .values(status="revoked", revoked_at=_now(), updated_at=_now())
            )
            if result.rowcount != 1:
                raise CredentialUnavailable(f"{platform} credential is missing")
            _sync_project_connection(conn, channel_id=channel_id, platform=platform)

    def rotate_all(self) -> int:
        rotated = 0
        with tx() as conn:
            rows = conn.execute(select(schema.channel_credentials)).all()
            for row in rows:
                if row.key_version == self.cipher.active_version:
                    continue
                encrypted = self.cipher.reencrypt(
                    row.channel_id, row.platform, self._payload(row)
                )
                conn.execute(
                    schema.channel_credentials.update()
                    .where(schema.channel_credentials.c.id == row.id)
                    .values(
                        ciphertext=encrypted.ciphertext,
                        nonce=encrypted.nonce,
                        key_version=encrypted.key_version,
                        updated_at=_now(),
                    )
                )
                rotated += 1
            rotated += rotate_active_sessions(conn, self.cipher)
        return rotated

    def create_youtube_attempt(
        self, channel_id: str, configuration: dict, *, ttl_minutes: int = 10
    ) -> tuple[str, str]:
        raw_state = secrets.token_urlsafe(32)
        state_hash = hashlib.sha256(raw_state.encode()).hexdigest()
        attempt_id = uuid.uuid4().hex
        encrypted = self.cipher.encrypt(
            channel_id, "youtube-oauth-attempt", configuration
        )
        with tx() as conn:
            conn.execute(schema.channel_connection_attempts.insert().values(
                id=attempt_id, channel_id=channel_id, platform="youtube",
                state_hash=state_hash, ciphertext=encrypted.ciphertext,
                nonce=encrypted.nonce, key_version=encrypted.key_version,
                expires_at=_now() + dt.timedelta(minutes=ttl_minutes),
                created_at=_now(),
            ))
        return attempt_id, raw_state

    def consume_youtube_attempt(self, channel_id: str, raw_state: str) -> dict:
        state_hash = hashlib.sha256(raw_state.encode()).hexdigest()
        table = schema.channel_connection_attempts
        now = _now()
        with tx() as conn:
            result = conn.execute(
                table.update().where(
                    table.c.channel_id == channel_id,
                    table.c.platform == "youtube",
                    table.c.state_hash == state_hash,
                    table.c.consumed_at.is_(None),
                    table.c.expires_at > now,
                ).values(consumed_at=now)
            )
            if result.rowcount != 1:
                raise OAuthAttemptUnavailable("OAuth connection attempt is unavailable")
            row = conn.execute(select(table).where(
                table.c.channel_id == channel_id,
                table.c.state_hash == state_hash,
            )).one()
        return self.cipher.decrypt(
            channel_id, "youtube-oauth-attempt", self._payload(row)
        )


def connected_platforms_by_channel(conn, channel_ids) -> dict[str, list[str]]:
    """Group platforms with a live credential, keyed by channel_id.

    channels.platform_accounts is written once as {} at channel creation and
    never updated, so it cannot be used to answer "what's connected". This
    reads the table that is actually maintained. status defaults to
    "connected" (not "active") and isn't a reliable filter on its own --
    revoked_at IS NULL is the one column the revoke flow always sets, so it's
    the authoritative "still connected" test regardless of status vocabulary.
    """
    ids = list(channel_ids)
    if not ids:
        return {}
    rows = conn.execute(
        select(
            schema.channel_credentials.c.channel_id,
            schema.channel_credentials.c.platform,
        ).where(
            schema.channel_credentials.c.channel_id.in_(ids),
            schema.channel_credentials.c.revoked_at.is_(None),
        )
    ).all()
    result: dict[str, list[str]] = {}
    for row in rows:
        result.setdefault(row.channel_id, []).append(row.platform)
    return result
