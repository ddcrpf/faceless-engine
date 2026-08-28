"""Operator-triggered reconciliation using a temporary fenced video claim."""

from __future__ import annotations

import datetime as dt
import tempfile
import uuid
from pathlib import Path

from sqlalchemy import desc, or_, select

from engine import schema, storage
from engine.credential_crypto import CredentialCipher
from engine.db import tx
from engine.pipeline import WorkClaim
from engine.publication_resolutions import record_reconciliation_found
from engine.publications import OperationConflict
from engine.reconciliation import (
    DefinitelyAbsent,
    Found,
    Resumable,
    reconcile_instagram_publication,
    reconcile_publication,
)
from engine.states import State


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _claim(publication_id: int) -> tuple[WorkClaim, str, str]:
    now = _now()
    token = uuid.uuid4().hex
    with tx() as conn:
        row = conn.execute(
            select(
                schema.publications.c.video_id,
                schema.publications.c.channel_id,
                schema.publications.c.operation_id,
                schema.publications.c.platform,
                schema.publications.c.state,
                schema.videos.c.state.label("video_state"),
            )
            .select_from(
                schema.publications.join(
                    schema.videos,
                    schema.publications.c.video_id == schema.videos.c.id,
                )
            )
            .where(schema.publications.c.id == publication_id)
        ).first()
        if row is None:
            raise OperationConflict("publication not found")
        if row.state != "reconciliation_required" or row.video_state != "publishing":
            raise OperationConflict("publication is not awaiting reconciliation")
        result = conn.execute(
            schema.videos.update()
            .where(
                schema.videos.c.id == row.video_id,
                schema.videos.c.state == "publishing",
                or_(
                    schema.videos.c.lease_expires_at.is_(None),
                    schema.videos.c.lease_expires_at <= now,
                ),
            )
            .values(
                lease_token=token,
                leased_by="operator-reconciliation",
                lease_expires_at=now + dt.timedelta(minutes=30),
                attempt_started_at=now,
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            raise OperationConflict("publication is currently owned by another worker")
    claim = WorkClaim(row.video_id, State.PUBLISHING, token, "operator-reconciliation")
    return claim, row.operation_id, row.platform


def _release(claim: WorkClaim, *, clear_hold: bool) -> None:
    values = {
        "lease_token": None,
        "leased_by": None,
        "lease_expires_at": None,
        "attempt_started_at": None,
        "updated_at": _now(),
    }
    if clear_hold:
        values |= {"hold_reason": None, "held_at": None, "next_attempt_at": None}
    with tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(
                schema.videos.c.id == claim.video_id,
                schema.videos.c.lease_token == claim.lease_token,
            )
            .values(**values)
        )


def _reconcile_youtube(publication_id: int, claim: WorkClaim, client, cipher):
    """YouTube probes the resumable session, which needs the render's length."""
    with tx() as conn:
        render_uri = conn.execute(
            select(schema.assets.c.uri)
            .where(
                schema.assets.c.video_id == claim.video_id,
                schema.assets.c.kind == "render",
            )
            .order_by(desc(schema.assets.c.created_at))
            .limit(1)
        ).scalar_one()
    with tempfile.TemporaryDirectory() as tmp_dir:
        render_path = Path(tmp_dir) / "render.mp4"
        storage.download(render_uri, render_path)
        return reconcile_publication(
            publication_id,
            claim=claim,
            client=client,
            cipher=cipher,
            content_length=render_path.stat().st_size,
            attempt_kind="operator_reconcile",
        )


def run_operator_reconciliation(
    publication_id: int,
    *,
    client,
    cipher: CredentialCipher,
):
    claim, operation_id, platform = _claim(publication_id)
    clear_hold = False
    try:
        if platform == "instagram":
            # The container answers the question by itself: no encrypted session
            # to resume and no byte range to probe, so the render is not needed.
            result = reconcile_instagram_publication(
                publication_id,
                claim=claim,
                client=client,
                attempt_kind="operator_reconcile",
            )
        else:
            result = _reconcile_youtube(publication_id, claim, client, cipher)
        # DefinitelyAbsent releases the hold too: the operator asked, and the
        # answer was that no post exists. Leaving the hold on would strand a
        # production that the bounded retry path can now finish by itself.
        clear_hold = isinstance(result, (Found, Resumable, DefinitelyAbsent))
        if isinstance(result, Found):
            with tx() as conn:
                record_reconciliation_found(
                    conn, publication_id, prior_operation_id=operation_id
                )
        return result
    finally:
        _release(claim, clear_hold=clear_hold)
