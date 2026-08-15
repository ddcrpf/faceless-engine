"""Encrypted YouTube resumable-session persistence and key rotation."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select

from engine import schema
from engine.credential_crypto import CredentialCipher, EncryptedPayload
from engine.pipeline import WorkClaim
from engine.publications import OperationConflict, claim_is_current, fenced_operation


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _scope(operation_id: str) -> str:
    return f"youtube-upload-session:{operation_id}"


def store_session_uri(
    conn,
    claim: WorkClaim,
    publication_id: int,
    attempt_id: int,
    uri: str,
    cipher: CredentialCipher,
) -> None:
    operation = fenced_operation(conn, claim, publication_id)
    encrypted = cipher.encrypt(
        operation.channel_id,
        _scope(operation.operation_id),
        {"session_uri": uri},
    )
    result = conn.execute(
        schema.publication_attempts.update()
        .where(
            schema.publication_attempts.c.id == attempt_id,
            schema.publication_attempts.c.publication_id == publication_id,
            schema.publication_attempts.c.operation_id == operation.operation_id,
            schema.publication_attempts.c.lease_token == claim.lease_token,
            schema.publication_attempts.c.state.in_(("started", "progress")),
            claim_is_current(claim),
        )
        .values(
            state="progress",
            session_ciphertext=encrypted.ciphertext,
            session_nonce=encrypted.nonce,
            session_key_version=encrypted.key_version,
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        raise OperationConflict("publication operation changed")


def load_session_uri(
    conn, publication_id: int, attempt_id: int, cipher: CredentialCipher
) -> str:
    row = conn.execute(
        select(
            schema.publications.c.channel_id,
            schema.publication_attempts.c.operation_id,
            schema.publication_attempts.c.session_ciphertext,
            schema.publication_attempts.c.session_nonce,
            schema.publication_attempts.c.session_key_version,
        )
        .select_from(
            schema.publications.join(
                schema.publication_attempts,
                schema.publication_attempts.c.publication_id == schema.publications.c.id,
            )
        )
        .where(
            schema.publications.c.id == publication_id,
            schema.publication_attempts.c.id == attempt_id,
        )
    ).first()
    if row is None or not all(
        (row.session_ciphertext, row.session_nonce, row.session_key_version)
    ):
        raise OperationConflict("publication session is unavailable")
    payload = cipher.decrypt(
        row.channel_id,
        _scope(row.operation_id),
        EncryptedPayload(
            row.session_ciphertext, row.session_nonce, row.session_key_version
        ),
    )
    uri = payload.get("session_uri")
    if not isinstance(uri, str) or not uri:
        raise OperationConflict("publication session is invalid")
    return uri


def rotate_active_sessions(conn, cipher: CredentialCipher) -> int:
    rows = conn.execute(
        select(
            schema.publication_attempts.c.id,
            schema.publication_attempts.c.session_ciphertext,
            schema.publication_attempts.c.session_nonce,
            schema.publication_attempts.c.session_key_version,
            schema.publications.c.channel_id,
            schema.publications.c.operation_id,
        )
        .select_from(
            schema.publication_attempts.join(
                schema.publications,
                schema.publication_attempts.c.publication_id == schema.publications.c.id,
            )
        )
        .where(
            schema.publications.c.state.in_(
                ("uploading", "reconciling", "reconciliation_required")
            ),
            schema.publication_attempts.c.session_ciphertext.is_not(None),
            schema.publication_attempts.c.session_key_version != cipher.active_version,
            schema.publication_attempts.c.operation_id
            == schema.publications.c.operation_id,
        )
    ).all()
    for row in rows:
        encrypted = cipher.reencrypt(
            row.channel_id,
            _scope(row.operation_id),
            EncryptedPayload(
                row.session_ciphertext,
                row.session_nonce,
                row.session_key_version,
            ),
        )
        conn.execute(
            schema.publication_attempts.update()
            .where(schema.publication_attempts.c.id == row.id)
            .values(
                session_ciphertext=encrypted.ciphertext,
                session_nonce=encrypted.nonce,
                session_key_version=encrypted.key_version,
                updated_at=_now(),
            )
        )
    return len(rows)
