"""Deterministic recovery for interrupted publication operations."""

from dataclasses import dataclass

from sqlalchemy import desc, select

from engine import schema
from engine.credential_crypto import CredentialCipher
from engine.db import tx
from engine.pipeline import WorkClaim
from engine.platforms.instagram_transport import ContainerStatus
from engine.platforms.youtube import UploadResult
from engine.platforms.youtube_resumable import (
    UploadOutcomeUnknown,
    UploadSessionInterrupted,
    UploadStillInProgress,
)
from engine.publication_attempts import (
    begin_attempt,
    mark_definite_failure,
    mark_live,
    require_reconciliation,
)
from engine.publication_containers import load_container
from engine.publication_progress import mark_resumable
from engine.publication_sessions import load_session_uri
from engine.publications import PublicationState, RemotePublication


@dataclass(frozen=True)
class Found:
    video_id: str
    url: str


@dataclass(frozen=True)
class Resumable:
    confirmed_bytes: int


@dataclass(frozen=True)
class DefinitelyAbsent:
    reason: str


@dataclass(frozen=True)
class Unresolved:
    reason: str


@dataclass(frozen=True)
class _PreparedReconciliation:
    attempt_id: int
    operation_marker: str
    session_uri: str | None


def _existing_result(row):
    state = PublicationState(row.state)
    if state is PublicationState.LIVE:
        return Found(row.platform_video_id, row.url)
    if state is PublicationState.RECONCILIATION_REQUIRED:
        return Unresolved(row.ambiguity_code or "publication.reconciliation_required")
    return None


def _prepare(
    publication_id: int,
    claim: WorkClaim,
    cipher: CredentialCipher,
    attempt_kind: str,
) -> _PreparedReconciliation | Found | Unresolved:
    with tx() as conn:
        publication = conn.execute(
            select(schema.publications).where(
                schema.publications.c.id == publication_id
            )
        ).one()
        existing = _existing_result(publication)
        if isinstance(existing, Found) or (
            isinstance(existing, Unresolved) and attempt_kind != "operator_reconcile"
        ):
            return existing
        session_attempt_id = conn.execute(
            select(schema.publication_attempts.c.id)
            .where(
                schema.publication_attempts.c.publication_id == publication_id,
                schema.publication_attempts.c.operation_id
                == publication.operation_id,
                schema.publication_attempts.c.session_ciphertext.is_not(None),
            )
            .order_by(desc(schema.publication_attempts.c.attempt_number))
            .limit(1)
        ).scalar()
        attempt = begin_attempt(conn, claim, publication_id, attempt_kind)
        session_uri = (
            load_session_uri(conn, publication_id, session_attempt_id, cipher)
            if session_attempt_id is not None
            else None
        )
        return _PreparedReconciliation(
            attempt.id, publication.operation_marker, session_uri
        )


def _remote(result: UploadResult) -> RemotePublication:
    return RemotePublication(result.platform_video_id, result.url)


def _mark_found(
    publication_id: int,
    claim: WorkClaim,
    attempt_id: int,
    result: UploadResult,
) -> Found:
    with tx() as conn:
        mark_live(conn, claim, publication_id, attempt_id, _remote(result))
    return Found(result.platform_video_id, result.url)


def _mark_unresolved(
    publication_id: int, claim: WorkClaim, attempt_id: int, code: str
) -> Unresolved:
    with tx() as conn:
        require_reconciliation(conn, claim, publication_id, attempt_id, code)
    return Unresolved(code)


def reconcile_publication(
    publication_id: int,
    *,
    claim: WorkClaim,
    client,
    cipher: CredentialCipher,
    content_length: int,
    attempt_kind: str = "automatic_reconcile",
) -> Found | Resumable | DefinitelyAbsent | Unresolved:
    prepared = _prepare(publication_id, claim, cipher, attempt_kind)
    if isinstance(prepared, (Found, Unresolved)):
        return prepared

    if prepared.session_uri:
        try:
            status = client.probe_upload(prepared.session_uri, content_length)
        except (UploadSessionInterrupted, UploadOutcomeUnknown):
            status = None
        if isinstance(status, UploadResult):
            return _mark_found(publication_id, claim, prepared.attempt_id, status)
        if isinstance(status, UploadStillInProgress):
            with tx() as conn:
                mark_resumable(
                    conn,
                    claim,
                    publication_id,
                    prepared.attempt_id,
                    status.confirmed_bytes,
                )
            return Resumable(status.confirmed_bytes)

    try:
        found = client.find_upload_by_marker(prepared.operation_marker)
    except UploadOutcomeUnknown as exc:
        code = exc.code
        return _mark_unresolved(publication_id, claim, prepared.attempt_id, code)
    if found is not None:
        return _mark_found(publication_id, claim, prepared.attempt_id, found)
    return _mark_unresolved(
        publication_id,
        claim,
        prepared.attempt_id,
        "youtube.marker_not_found",
    )


# --------------------------------------------------------------------------
# Instagram
# --------------------------------------------------------------------------
#
# Container-first rather than session-first. Meta holds the container state, so
# unlike YouTube there is no encrypted session to resume and no marker to search
# for -- the container itself answers the question. There is deliberately no
# caption marker: an Instagram caption is the copy the audience reads.


def _mark_instagram_absent(
    publication_id: int, claim: WorkClaim, code: str, attempt_kind: str
) -> DefinitelyAbsent:
    """Record that no public post exists, so the bounded retry path can resume.

    `new_upload` accepts `failed`, so the next tick opens a fresh container. A
    new container cannot duplicate a post that was never created -- which is
    why this is a definite failure and not an operator escalation.
    """
    with tx() as conn:
        attempt = begin_attempt(conn, claim, publication_id, attempt_kind)
        mark_definite_failure(conn, claim, publication_id, attempt.id, code)
    return DefinitelyAbsent(code)


def _mark_instagram_unresolved(
    publication_id: int, claim: WorkClaim, code: str, attempt_kind: str
) -> Unresolved:
    """Record a genuinely ambiguous outcome for an operator to resolve."""
    with tx() as conn:
        attempt = begin_attempt(conn, claim, publication_id, attempt_kind)
        require_reconciliation(conn, claim, publication_id, attempt.id, code)
    return Unresolved(code)


def reconcile_instagram_publication(
    publication_id: int,
    *,
    claim: WorkClaim,
    client,
    attempt_kind: str = "automatic_reconcile",
):
    with tx() as conn:
        row = conn.execute(
            select(schema.publications).where(schema.publications.c.id == publication_id)
        ).one()
        existing = _existing_result(row)
        # An operator asking again is asking us to re-read the container, so an
        # already-recorded ambiguity must not short-circuit the check. A
        # resolved publication still short-circuits: it is settled.
        if isinstance(existing, Found) or (
            isinstance(existing, Unresolved) and attempt_kind != "operator_reconcile"
        ):
            return existing
        container_id = load_container(conn, publication_id)

    if not container_id:
        # No container was ever recorded, so no Reel can exist for this
        # operation. Refusing to guess is the whole point.
        return _mark_instagram_absent(
            publication_id, claim, "instagram.no_container", attempt_kind
        )

    status = client.container_status(container_id)

    if status == ContainerStatus.PUBLISHED.value:
        # A Reel exists, but nothing ties it to THIS operation. Instagram has no
        # equivalent of the YouTube operation marker -- deliberately, because an
        # Instagram caption is the copy the audience reads -- so the media
        # listing cannot identify our post. Taking the most recent item would
        # attribute a Reel the creator published manually, or from another
        # system, to this production. An operator names the media id instead.
        media = client.find_recent_media()
        code = (
            "instagram.published_media_missing"
            if not media
            else "instagram.published_media_ambiguous"
        )
        return _mark_instagram_unresolved(publication_id, claim, code, attempt_kind)

    if status == ContainerStatus.FINISHED.value:
        # Processed but never published. Publishing it is safe: the container is
        # consumed on first publish, so it cannot produce a second post.
        return Resumable(0)

    if status in (ContainerStatus.ERROR.value, ContainerStatus.EXPIRED.value):
        return _mark_instagram_absent(
            publication_id, claim, f"instagram.container_{status.lower()}", attempt_kind
        )

    # Still encoding after `await_container` already polled to its documented
    # limit. Whether a Reel appears is genuinely unknown from here.
    return _mark_instagram_unresolved(
        publication_id, claim, "instagram.container_in_progress", attempt_kind
    )
