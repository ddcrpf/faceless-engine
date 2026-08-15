"""Publication attempt state transitions and finalization."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import func, select

from engine import schema
from engine.pipeline import LeaseLost, WorkClaim
from engine.publications import (
    OperationConflict,
    PublicationState,
    RemotePublication,
    claim_channel_id,
    claim_is_current,
    fenced_operation,
)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@dataclass(frozen=True)
class PublicationAttempt:
    id: int
    number: int


_ATTEMPT_TARGETS = {
    "new_upload": ({PublicationState.PENDING, PublicationState.FAILED}, PublicationState.UPLOADING),
    "resume": (
        {PublicationState.UPLOADING, PublicationState.RECONCILING},
        PublicationState.UPLOADING,
    ),
    "automatic_reconcile": (
        {PublicationState.UPLOADING, PublicationState.RECONCILING},
        PublicationState.RECONCILING,
    ),
    "operator_reconcile": (
        {PublicationState.RECONCILING, PublicationState.RECONCILIATION_REQUIRED},
        PublicationState.RECONCILING,
    ),
}

_SAFE_ERROR_CODES = {
    "youtube.definite_rejection",
    "youtube.outcome_unknown",
    "youtube.session_interrupted",
    "youtube.session_expired",
    "youtube.marker_not_found",
    "youtube.multiple_marker_matches",
    "youtube.malformed_response",
}


def begin_attempt(
    conn, claim: WorkClaim, publication_id: int, kind: str
) -> PublicationAttempt:
    channel_id = claim_channel_id(conn, claim)
    if kind not in _ATTEMPT_TARGETS:
        raise ValueError("invalid publication attempt kind")
    allowed_states, target_state = _ATTEMPT_TARGETS[kind]
    table = schema.publications
    row = conn.execute(
        select(table).where(
            table.c.id == publication_id,
            table.c.channel_id == channel_id,
            table.c.video_id == claim.video_id,
        )
    ).first()
    if row is None:
        raise OperationConflict("publication operation is unavailable")
    state = PublicationState(row.state)
    if state not in allowed_states:
        raise OperationConflict(f"cannot start {kind} from {state.value}")

    now = _now()
    result = conn.execute(
        table.update()
        .where(
            table.c.id == publication_id,
            table.c.operation_id == row.operation_id,
            table.c.state == state.value,
            claim_is_current(claim),
        )
        .values(
            state=target_state.value,
            attempt_count=table.c.attempt_count + 1,
            upload_lease_token=claim.lease_token,
            upload_started_at=func.coalesce(table.c.upload_started_at, now),
            last_attempt_at=now,
            updated_at=now,
            ambiguity_code=None,
        )
    )
    if result.rowcount != 1:
        raise OperationConflict("publication operation changed")
    attempt_number = int(row.attempt_count) + 1
    inserted = conn.execute(
        schema.publication_attempts.insert().values(
            publication_id=publication_id,
            operation_id=row.operation_id,
            attempt_number=attempt_number,
            lease_token=claim.lease_token,
            kind=kind,
            state="started",
            started_at=now,
            updated_at=now,
        )
    )
    return PublicationAttempt(int(inserted.inserted_primary_key[0]), attempt_number)


def _finish_attempt(
    conn, claim, publication_id, operation_id, attempt_id, **values
) -> None:
    result = conn.execute(
        schema.publication_attempts.update()
        .where(
            schema.publication_attempts.c.id == attempt_id,
            schema.publication_attempts.c.publication_id == publication_id,
            schema.publication_attempts.c.operation_id == operation_id,
            schema.publication_attempts.c.lease_token == claim.lease_token,
            schema.publication_attempts.c.state.in_(("started", "progress")),
            claim_is_current(claim),
        )
        .values(**values)
    )
    if result.rowcount != 1:
        raise OperationConflict("publication attempt changed")


def mark_live(
    conn,
    claim: WorkClaim,
    publication_id: int,
    attempt_id: int,
    remote: RemotePublication,
) -> None:
    operation = fenced_operation(conn, claim, publication_id)
    now = _now()
    _finish_attempt(
        conn,
        claim,
        publication_id,
        operation.operation_id,
        attempt_id,
        state="succeeded",
        platform_video_id=remote.video_id,
        completed_at=now,
        updated_at=now,
    )
    result = conn.execute(
        schema.publications.update()
        .where(
            schema.publications.c.id == publication_id,
            schema.publications.c.operation_id == operation.operation_id,
            schema.publications.c.upload_lease_token == claim.lease_token,
            claim_is_current(claim),
        )
        .values(
            state=PublicationState.LIVE.value,
            platform_video_id=remote.video_id,
            url=remote.url,
            published_at=now,
            reconciled_at=now,
            upload_lease_token=None,
            ambiguity_code=None,
            last_error=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {claim.video_id}")


def _finish_with_error(
    conn,
    claim: WorkClaim,
    publication_id: int,
    attempt_id: int,
    code: str,
    *,
    publication_state: PublicationState,
    attempt_state: str,
) -> None:
    if code not in _SAFE_ERROR_CODES:
        raise ValueError("invalid safe error code")
    operation = fenced_operation(conn, claim, publication_id)
    now = _now()
    _finish_attempt(
        conn,
        claim,
        publication_id,
        operation.operation_id,
        attempt_id,
        state=attempt_state,
        safe_error_code=code,
        completed_at=now,
        updated_at=now,
    )
    result = conn.execute(
        schema.publications.update()
        .where(
            schema.publications.c.id == publication_id,
            schema.publications.c.operation_id == operation.operation_id,
            schema.publications.c.upload_lease_token == claim.lease_token,
            claim_is_current(claim),
        )
        .values(
            state=publication_state.value,
            upload_lease_token=None,
            ambiguity_code=(
                code
                if publication_state is PublicationState.RECONCILIATION_REQUIRED
                else None
            ),
            last_error=code,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {claim.video_id}")


def mark_definite_failure(
    conn, claim: WorkClaim, publication_id: int, attempt_id: int, code: str
) -> None:
    _finish_with_error(
        conn,
        claim,
        publication_id,
        attempt_id,
        code,
        publication_state=PublicationState.FAILED,
        attempt_state="definite_failure",
    )


def mark_resumable(
    conn,
    claim: WorkClaim,
    publication_id: int,
    attempt_id: int,
    confirmed_bytes: int,
) -> None:
    operation = fenced_operation(conn, claim, publication_id)
    now = _now()
    _finish_attempt(
        conn,
        claim,
        publication_id,
        operation.operation_id,
        attempt_id,
        state="succeeded",
        bytes_confirmed=confirmed_bytes,
        completed_at=now,
        updated_at=now,
    )
    result = conn.execute(
        schema.publications.update()
        .where(
            schema.publications.c.id == publication_id,
            schema.publications.c.operation_id == operation.operation_id,
            schema.publications.c.upload_lease_token == claim.lease_token,
            claim_is_current(claim),
        )
        .values(
            state=PublicationState.UPLOADING.value,
            upload_lease_token=None,
            ambiguity_code=None,
            reconciled_at=now,
            last_error=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        raise LeaseLost(f"lease lost for {claim.video_id}")


def require_reconciliation(
    conn, claim: WorkClaim, publication_id: int, attempt_id: int, code: str
) -> None:
    _finish_with_error(
        conn,
        claim,
        publication_id,
        attempt_id,
        code,
        publication_state=PublicationState.RECONCILIATION_REQUIRED,
        attempt_state="ambiguous",
    )
