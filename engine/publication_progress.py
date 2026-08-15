"""Progress updates for durable publication attempts."""

import datetime as dt

from sqlalchemy import case

from engine import schema
from engine.pipeline import LeaseLost, WorkClaim
from engine.publication_attempts import finish_attempt
from engine.publications import (
    OperationConflict,
    PublicationState,
    claim_is_current,
    fenced_operation,
)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def record_progress(
    conn,
    claim: WorkClaim,
    publication_id: int,
    attempt_id: int,
    confirmed_bytes: int,
) -> None:
    if confirmed_bytes < 0:
        raise ValueError("confirmed bytes must be non-negative")
    operation = fenced_operation(conn, claim, publication_id)
    table = schema.publication_attempts
    result = conn.execute(
        table.update()
        .where(
            table.c.id == attempt_id,
            table.c.publication_id == publication_id,
            table.c.operation_id == operation.operation_id,
            table.c.lease_token == claim.lease_token,
            table.c.state.in_(("started", "progress")),
            claim_is_current(claim),
        )
        .values(
            state="progress",
            bytes_confirmed=case(
                (table.c.bytes_confirmed.is_(None), confirmed_bytes),
                (table.c.bytes_confirmed < confirmed_bytes, confirmed_bytes),
                else_=table.c.bytes_confirmed,
            ),
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        raise OperationConflict("publication operation changed")


def mark_resumable(
    conn,
    claim: WorkClaim,
    publication_id: int,
    attempt_id: int,
    confirmed_bytes: int,
) -> None:
    operation = fenced_operation(conn, claim, publication_id)
    now = _now()
    finish_attempt(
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
