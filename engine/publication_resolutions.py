"""Audited operator resolutions for ambiguous publication operations."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import select

from engine import schema
from engine.publications import OperationConflict, PublicationState


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _unresolved(conn, publication_id: int):
    row = conn.execute(
        select(schema.publications).where(
            schema.publications.c.id == publication_id,
            schema.publications.c.state
            == PublicationState.RECONCILIATION_REQUIRED.value,
        )
    ).first()
    if row is None:
        raise OperationConflict("publication is not awaiting reconciliation")
    return row


def _account(conn, channel_id: str, platform: str) -> tuple[str, str]:
    """Identity of the account this operation targeted.

    The platform comes from the publication row, never from a constant. A
    hardcoded platform here made every Instagram resolution either fail or
    attribute the decision to the wrong account.
    """
    row = conn.execute(
        select(schema.channel_credentials.c.metadata).where(
            schema.channel_credentials.c.channel_id == channel_id,
            schema.channel_credentials.c.platform == platform,
            schema.channel_credentials.c.status == "connected",
        )
    ).first()
    metadata = (row.metadata if row else None) or {}
    account_id = str(metadata.get("account_id", ""))
    if not account_id:
        raise OperationConflict(f"verified {platform} account is unavailable")
    return account_id, str(metadata.get("account_handle", ""))


def _recorded_account_id(conn, channel_id: str, platform: str) -> str:
    row = conn.execute(
        select(schema.channel_credentials.c.metadata).where(
            schema.channel_credentials.c.channel_id == channel_id,
            schema.channel_credentials.c.platform == platform,
        )
    ).first()
    metadata = (row.metadata if row else None) or {}
    return str(metadata.get("account_id") or "unavailable")


def _event(
    conn,
    row,
    *,
    action: str,
    note: str,
    account_id: str,
    replacement_operation_id: str | None = None,
) -> None:
    conn.execute(
        schema.publication_resolution_events.insert().values(
            publication_id=row.id,
            prior_operation_id=row.operation_id,
            replacement_operation_id=replacement_operation_id,
            action=action,
            note=note,
            confirmed_account_id=account_id,
        )
    )


def retry_with_risk(
    conn,
    publication_id: int,
    *,
    confirmed_account_id: str,
    note: str,
) -> None:
    row = _unresolved(conn, publication_id)
    account_id, _ = _account(conn, row.channel_id, row.platform)
    if confirmed_account_id != account_id:
        raise OperationConflict("confirmed account does not match the verified account")
    replacement_id = str(uuid.uuid4())
    result = conn.execute(
        schema.publications.update()
        .where(
            schema.publications.c.id == row.id,
            schema.publications.c.operation_id == row.operation_id,
            schema.publications.c.state
            == PublicationState.RECONCILIATION_REQUIRED.value,
        )
        .values(
            operation_id=replacement_id,
            operation_marker=f"faceless-engine-op:{replacement_id}",
            state=PublicationState.PENDING.value,
            upload_started_at=None,
            last_attempt_at=None,
            reconciled_at=None,
            ambiguity_code=None,
            upload_lease_token=None,
            platform_video_id=None,
            url=None,
            published_at=None,
            last_error=None,
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        raise OperationConflict("publication resolution conflicted")
    _event(
        conn,
        row,
        action="retry_with_risk",
        note=note,
        account_id=account_id,
        replacement_operation_id=replacement_id,
    )
    conn.execute(
        schema.videos.update()
        .where(
            schema.videos.c.id == row.video_id,
            schema.videos.c.channel_id == row.channel_id,
            schema.videos.c.hold_reason
            == "publication.reconciliation_required",
        )
        .values(hold_reason=None, held_at=None, next_attempt_at=None, updated_at=_now())
    )


def resolve_remote(
    conn,
    publication_id: int,
    *,
    platform_video_id: str,
    url: str,
    action: str,
    note: str,
) -> None:
    row = _unresolved(conn, publication_id)
    account_id, _ = _account(conn, row.channel_id, row.platform)
    now = _now()
    result = conn.execute(
        schema.publications.update()
        .where(
            schema.publications.c.id == row.id,
            schema.publications.c.operation_id == row.operation_id,
            schema.publications.c.state
            == PublicationState.RECONCILIATION_REQUIRED.value,
        )
        .values(
            state=PublicationState.LIVE.value,
            platform_video_id=platform_video_id,
            url=url,
            published_at=now,
            reconciled_at=now,
            upload_lease_token=None,
            ambiguity_code=None,
            last_error=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        raise OperationConflict("publication resolution conflicted")
    _event(conn, row, action=action, note=note, account_id=account_id)
    conn.execute(
        schema.videos.update()
        .where(
            schema.videos.c.id == row.video_id,
            schema.videos.c.channel_id == row.channel_id,
            schema.videos.c.hold_reason
            == "publication.reconciliation_required",
        )
        .values(hold_reason=None, held_at=None, next_attempt_at=None, updated_at=now)
    )


def record_reconciliation_found(
    conn, publication_id: int, *, prior_operation_id: str
) -> None:
    row = conn.execute(
        select(schema.publications).where(
            schema.publications.c.id == publication_id,
            schema.publications.c.operation_id == prior_operation_id,
            schema.publications.c.state == PublicationState.LIVE.value,
        )
    ).first()
    if row is None:
        raise OperationConflict("publication resolution conflicted")
    account_id, _ = _account(conn, row.channel_id, row.platform)
    # The evidence differs by platform, and the audit record must say which was
    # used: YouTube matches the operation marker, Instagram can only confirm
    # that the operation's own container reported the post.
    note = (
        "Provider reconciliation found the exact operation marker."
        if row.platform == "youtube"
        else "Provider reconciliation confirmed this operation's container."
    )
    _event(
        conn,
        row,
        action="reconcile_found",
        note=note,
        account_id=account_id,
    )


def abandon(conn, publication_id: int, *, note: str) -> None:
    row = _unresolved(conn, publication_id)
    account_id = _recorded_account_id(conn, row.channel_id, row.platform)
    result = conn.execute(
        schema.publications.update()
        .where(
            schema.publications.c.id == row.id,
            schema.publications.c.operation_id == row.operation_id,
            schema.publications.c.state
            == PublicationState.RECONCILIATION_REQUIRED.value,
        )
        .values(
            state=PublicationState.REMOVED.value,
            upload_lease_token=None,
            updated_at=_now(),
        )
    )
    if result.rowcount != 1:
        raise OperationConflict("publication resolution conflicted")
    _event(conn, row, action="abandon", note=note, account_id=account_id)
    conn.execute(
        schema.videos.update()
        .where(
            schema.videos.c.id == row.video_id,
            schema.videos.c.channel_id == row.channel_id,
        )
        .values(
            hold_reason="publication.abandoned",
            held_at=_now(),
            updated_at=_now(),
        )
    )
