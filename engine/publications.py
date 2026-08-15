"""Durable publication operation identity and lease fencing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from engine import schema
from engine.pipeline import LeaseLost, WorkClaim


class PublicationState(StrEnum):
    PENDING = "pending"
    UPLOADING = "uploading"
    RECONCILING = "reconciling"
    LIVE = "live"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    REMOVED = "removed"


class OperationConflict(RuntimeError):
    pass


@dataclass(frozen=True)
class RemotePublication:
    video_id: str
    url: str


@dataclass(frozen=True)
class PublicationOperation:
    id: int
    operation_id: str
    operation_marker: str
    channel_id: str
    video_id: str
    platform: str
    state: PublicationState


def claim_channel_id(conn, claim: WorkClaim) -> str:
    row = conn.execute(
        select(schema.videos.c.channel_id).where(
            schema.videos.c.id == claim.video_id,
            schema.videos.c.state == claim.state.value,
            schema.videos.c.lease_token == claim.lease_token,
        )
    ).first()
    if row is None:
        raise LeaseLost(f"lease lost for {claim.video_id}")
    return row.channel_id


def claim_is_current(claim: WorkClaim):
    return exists(
        select(schema.videos.c.id).where(
            schema.videos.c.id == claim.video_id,
            schema.videos.c.state == claim.state.value,
            schema.videos.c.lease_token == claim.lease_token,
        )
    )


def _operation(row) -> PublicationOperation:
    return PublicationOperation(
        id=row.id,
        operation_id=row.operation_id,
        operation_marker=row.operation_marker,
        channel_id=row.channel_id,
        video_id=row.video_id,
        platform=row.platform,
        state=PublicationState(row.state),
    )


def ensure_operation(
    conn, claim: WorkClaim, platform: str
) -> PublicationOperation:
    channel_id = claim_channel_id(conn, claim)
    table = schema.publications
    existing = conn.execute(
        select(table).where(
            table.c.channel_id == channel_id,
            table.c.video_id == claim.video_id,
            table.c.platform == platform,
        )
    ).first()
    if existing:
        return _operation(existing)

    operation_id = str(uuid.uuid4())
    values = {
        "channel_id": channel_id,
        "video_id": claim.video_id,
        "platform": platform,
        "operation_id": operation_id,
        "operation_marker": f"faceless-engine-op:{operation_id}",
        "state": PublicationState.PENDING.value,
    }
    if conn.dialect.name == "postgresql":
        statement = postgresql_insert(table).values(**values).on_conflict_do_nothing(
            index_elements=[table.c.video_id, table.c.platform]
        )
    elif conn.dialect.name == "sqlite":
        statement = sqlite_insert(table).values(**values).on_conflict_do_nothing(
            index_elements=[table.c.video_id, table.c.platform]
        )
    else:
        statement = table.insert().values(**values)
    conn.execute(statement)
    row = conn.execute(
        select(table).where(
            table.c.channel_id == channel_id,
            table.c.video_id == claim.video_id,
            table.c.platform == platform,
        )
    ).one()
    return _operation(row)


def fenced_operation(conn, claim: WorkClaim, publication_id: int):
    channel_id = claim_channel_id(conn, claim)
    row = conn.execute(
        select(schema.publications).where(
            schema.publications.c.id == publication_id,
            schema.publications.c.channel_id == channel_id,
            schema.publications.c.video_id == claim.video_id,
            schema.publications.c.upload_lease_token == claim.lease_token,
            claim_is_current(claim),
        )
    ).first()
    if row is None:
        raise LeaseLost(f"lease lost for {claim.video_id}")
    return row
