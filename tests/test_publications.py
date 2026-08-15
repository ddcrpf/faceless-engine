from __future__ import annotations

import base64

import pytest
from sqlalchemy import select

from engine import schema
from engine.credential_crypto import CredentialCipher, CredentialKeyError
from engine.credentials import CredentialService
from engine.pipeline import LeaseLost, WorkClaim
from engine.publication_attempts import (
    begin_attempt,
    mark_definite_failure,
    mark_live,
    require_reconciliation,
)
from engine.publication_sessions import load_session_uri, store_session_uri
from engine.publications import (
    OperationConflict,
    PublicationState,
    RemotePublication,
    ensure_operation,
)
from engine.states import State


def _key(byte: int) -> str:
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode()


@pytest.fixture()
def cipher():
    return CredentialCipher.from_strings({"v1": _key(1)}, "v1")


@pytest.fixture()
def publishing_claim(tmp_db, channel, fake_llm):
    from engine.workers import topics as topics_worker

    channel_id, _, _ = channel
    topics_worker.propose_batch(channel_id, n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="publishing", lease_token="lease-1", leased_by="ticker-1")
        )
    return WorkClaim(video_id, State.PUBLISHING, "lease-1", "ticker-1")


def test_ensure_operation_is_idempotent_and_channel_scoped(tmp_db, publishing_claim):
    with tmp_db.tx() as conn:
        first = ensure_operation(conn, publishing_claim, "youtube")
        second = ensure_operation(conn, publishing_claim, "youtube")

    assert first == second
    assert first.channel_id == "ch1"
    assert first.video_id == publishing_claim.video_id
    assert first.platform == "youtube"
    assert first.state is PublicationState.PENDING
    assert first.operation_marker == f"faceless-engine-op:{first.operation_id}"


def test_ensure_operation_rejects_stale_video_lease(tmp_db, publishing_claim):
    stale = WorkClaim(
        publishing_claim.video_id,
        State.PUBLISHING,
        "stale-token",
        "ticker-2",
    )

    with tmp_db.tx() as conn, pytest.raises(LeaseLost):
        ensure_operation(conn, stale, "youtube")


def test_begin_attempt_appends_and_fences_operation(tmp_db, publishing_claim):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        publication = conn.execute(
            select(schema.publications).where(schema.publications.c.id == operation.id)
        ).one()
        stored_attempt = conn.execute(select(schema.publication_attempts)).one()

    assert attempt.number == 1
    assert publication.state == "uploading"
    assert publication.attempt_count == 1
    assert publication.upload_lease_token == publishing_claim.lease_token
    assert stored_attempt.lease_token == publishing_claim.lease_token
    assert stored_attempt.operation_id == operation.operation_id
    assert stored_attempt.kind == "new_upload"
    assert stored_attempt.state == "started"


def test_begin_attempt_rejects_state_that_could_duplicate_upload(
    tmp_db, publishing_claim
):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        with pytest.raises(OperationConflict, match="cannot start new_upload"):
            begin_attempt(conn, publishing_claim, operation.id, "new_upload")

    with tmp_db.tx() as conn:
        assert conn.execute(select(schema.publication_attempts)).all().__len__() == 1


def test_session_uri_is_encrypted_and_bound_to_channel_and_operation(
    tmp_db, publishing_claim, cipher
):
    session_uri = "https://upload.youtube.test/session/secret-value"
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        store_session_uri(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            session_uri,
            cipher,
        )
        row = conn.execute(select(schema.publication_attempts)).one()
        loaded = load_session_uri(conn, operation.id, attempt.id, cipher)

    assert loaded == session_uri
    assert session_uri.encode() not in row.session_ciphertext
    with pytest.raises(CredentialKeyError, match="decryption failed"):
        cipher.decrypt(
            "ch2",
            f"youtube-upload-session:{operation.operation_id}",
            cipher_payload(row),
        )
    with pytest.raises(CredentialKeyError, match="decryption failed"):
        cipher.decrypt(
            "ch1",
            "youtube-upload-session:different-operation",
            cipher_payload(row),
        )


def cipher_payload(row):
    from engine.credential_crypto import EncryptedPayload

    return EncryptedPayload(
        row.session_ciphertext,
        row.session_nonce,
        row.session_key_version,
    )


def test_mark_live_requires_current_lease_and_operation_id(
    tmp_db, publishing_claim, cipher
):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        remote = RemotePublication("yt-123", "https://youtube.test/shorts/yt-123")
        mark_live(conn, publishing_claim, operation.id, attempt.id, remote)

    with tmp_db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        stored_attempt = conn.execute(select(schema.publication_attempts)).one()
    assert publication.state == "live"
    assert publication.platform_video_id == "yt-123"
    assert publication.upload_lease_token is None
    assert stored_attempt.state == "succeeded"
    assert stored_attempt.platform_video_id == "yt-123"


def test_stale_lease_cannot_store_session_or_finalize(tmp_db, publishing_claim, cipher):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == publishing_claim.video_id)
            .values(lease_token="replacement")
        )
    with tmp_db.tx() as conn, pytest.raises(LeaseLost):
        store_session_uri(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            "https://upload.youtube.test/session/secret",
            cipher,
        )
    with tmp_db.tx() as conn, pytest.raises(LeaseLost):
        mark_live(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            RemotePublication("yt-123", "https://youtube.test/shorts/yt-123"),
        )


def test_superseded_operation_cannot_mutate_historical_attempt(
    tmp_db, publishing_claim, cipher
):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        conn.execute(
            schema.publications.update()
            .where(schema.publications.c.id == operation.id)
            .values(
                operation_id="replacement-operation",
                operation_marker="faceless-engine-op:replacement-operation",
            )
        )
        with pytest.raises(OperationConflict, match="operation changed"):
            store_session_uri(
                conn,
                publishing_claim,
                operation.id,
                attempt.id,
                "https://upload.youtube.test/session/old-operation",
                cipher,
            )

@pytest.mark.parametrize(
    ("mutation", "expected_state", "attempt_state"),
    [
        (mark_definite_failure, "failed", "definite_failure"),
        (require_reconciliation, "reconciliation_required", "ambiguous"),
    ],
)
def test_failure_outcomes_record_only_allowlisted_codes(
    tmp_db, publishing_claim, mutation, expected_state, attempt_state
):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        mutation(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            "youtube.outcome_unknown"
            if mutation is require_reconciliation
            else "youtube.definite_rejection",
        )

    with tmp_db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        stored_attempt = conn.execute(select(schema.publication_attempts)).one()
    assert publication.state == expected_state
    assert stored_attempt.state == attempt_state


def test_failure_outcomes_reject_unfiltered_error_text(tmp_db, publishing_claim):
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        with pytest.raises(ValueError, match="safe error code"):
            require_reconciliation(
                conn,
                publishing_claim,
                operation.id,
                attempt.id,
                "token=secret-provider-response",
            )


def test_key_rotation_reencrypts_active_upload_sessions(tmp_db, publishing_claim):
    old_cipher = CredentialCipher.from_strings({"v1": _key(1)}, "v1")
    rotating_cipher = CredentialCipher.from_strings(
        {"v1": _key(1), "v2": _key(2)}, "v2"
    )
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        store_session_uri(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            "https://upload.youtube.test/session/secret",
            old_cipher,
        )

    assert CredentialService(rotating_cipher).rotate_all() == 1

    active_only_cipher = CredentialCipher.from_strings({"v2": _key(2)}, "v2")
    with tmp_db.tx() as conn:
        assert (
            load_session_uri(conn, operation.id, attempt.id, active_only_cipher)
            == "https://upload.youtube.test/session/secret"
        )
        key_version = conn.execute(
            select(schema.publication_attempts.c.session_key_version)
        ).scalar_one()
    assert key_version == "v2"


def test_key_rotation_leaves_completed_session_evidence_unchanged(
    tmp_db, publishing_claim
):
    old_cipher = CredentialCipher.from_strings({"v1": _key(1)}, "v1")
    rotating_cipher = CredentialCipher.from_strings(
        {"v1": _key(1), "v2": _key(2)}, "v2"
    )
    with tmp_db.tx() as conn:
        operation = ensure_operation(conn, publishing_claim, "youtube")
        attempt = begin_attempt(conn, publishing_claim, operation.id, "new_upload")
        store_session_uri(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            "https://upload.youtube.test/session/completed",
            old_cipher,
        )
        mark_live(
            conn,
            publishing_claim,
            operation.id,
            attempt.id,
            RemotePublication("yt-123", "https://youtube.test/shorts/yt-123"),
        )

    assert CredentialService(rotating_cipher).rotate_all() == 0
    with tmp_db.tx() as conn:
        key_version = conn.execute(
            select(schema.publication_attempts.c.session_key_version)
        ).scalar_one()
    assert key_version == "v1"
