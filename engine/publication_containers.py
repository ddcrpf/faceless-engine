"""Durable storage for the Instagram media container id.

The container is Meta's server-side handle for an in-flight Reel. It is the
only thing that can answer "did this already post?" after a lost response, so
it must reach the database *before* the publish call, not after.

It lives in `publication_attempts.provider_request_id`, the column the schema
already reserves for a provider's own reference.
"""

import datetime as dt

from sqlalchemy import desc, select

from engine import schema
from engine.publications import OperationConflict, claim_is_current, fenced_operation


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def record_container(
    conn, claim, publication_id: int, attempt_id: int, container_id: str
) -> None:
    """Fenced exactly like progress: a stale lease must not overwrite a container."""
    if not container_id:
        raise ValueError("container id must not be empty")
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
        .values(state="progress", provider_request_id=container_id, updated_at=_now())
    )
    if result.rowcount != 1:
        raise OperationConflict("publication operation changed")


def load_container(conn, publication_id: int) -> str | None:
    """Most recent container recorded for this publication, if any."""
    table = schema.publication_attempts
    return conn.execute(
        select(table.c.provider_request_id)
        .where(
            table.c.publication_id == publication_id,
            table.c.provider_request_id.is_not(None),
        )
        .order_by(desc(table.c.attempt_number))
        .limit(1)
    ).scalar_one_or_none()
