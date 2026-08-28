"""Revision-safe lifecycle for production drafts."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema
from engine.briefs.operations import (
    DraftImmutable,
    DraftNotFound,
    OperationConflict,
    RevisionConflict,
    execute_operation,
)

_CREATOR_FIELDS = frozenset(
    {
        "working_title",
        "stream_key",
        "brief",
        "profile_override",
        "approval_override",
        "max_authorized_cost_cents",
    }
)


def create_draft(
    conn,
    *,
    actor_id: str,
    project_id: str,
    operation_key: str,
    request: Mapping[str, Any],
) -> dict[str, Any]:
    try:
        _require_member(conn, actor_id=actor_id, project_id=project_id)
        values = _creator_values(request)

        def mutate() -> tuple[str, dict[str, Any]]:
            now = _now()
            draft_id = str(uuid.uuid4())
            conn.execute(
                schema.production_drafts.insert().values(
                    id=draft_id,
                    project_id=project_id,
                    created_by_user_id=actor_id,
                    revision=1,
                    status="editable",
                    created_at=now,
                    updated_at=now,
                    **values,
                )
            )
            row = conn.execute(
                select(schema.production_drafts).where(
                    schema.production_drafts.c.id == draft_id
                )
            ).one()
            return draft_id, _project_draft(row)

        return execute_operation(
            conn,
            actor_id=actor_id,
            project_id=project_id,
            operation_key=operation_key,
            kind="create",
            draft_id=None,
            expected_revision=None,
            body=request,
            mutate=mutate,
        )
    except (OperationConflict, RevisionConflict, DraftImmutable, DraftNotFound):
        raise
    except SQLAlchemyError:
        raise OperationConflict("draft operation could not be completed safely") from None
    except Exception:
        raise OperationConflict("draft operation request is invalid") from None


def update_draft(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
    patch: Mapping[str, Any],
) -> dict[str, Any]:
    try:
        current = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
        values = _creator_values(patch)

        def mutate() -> tuple[str, dict[str, Any]]:
            result = conn.execute(
                schema.production_drafts.update()
                .where(
                    schema.production_drafts.c.id == draft_id,
                    schema.production_drafts.c.project_id == current.project_id,
                    schema.production_drafts.c.revision == expected_revision,
                    schema.production_drafts.c.status == "editable",
                )
                .values(
                    **values,
                    revision=schema.production_drafts.c.revision + 1,
                    updated_at=_now(),
                )
            )
            if result.rowcount != 1:
                _raise_update_conflict(conn, actor_id=actor_id, draft_id=draft_id)
            row = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
            return draft_id, _project_draft(row)

        return execute_operation(
            conn,
            actor_id=actor_id,
            project_id=current.project_id,
            operation_key=operation_key,
            kind="update",
            draft_id=draft_id,
            expected_revision=expected_revision,
            body=patch,
            mutate=mutate,
        )
    except (OperationConflict, RevisionConflict, DraftImmutable, DraftNotFound):
        raise
    except SQLAlchemyError:
        raise OperationConflict("draft operation could not be completed safely") from None
    except Exception:
        raise OperationConflict("draft operation request is invalid") from None


def archive_draft(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    expected_revision: int,
    operation_key: str,
) -> dict[str, Any]:
    try:
        current = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)

        def mutate() -> tuple[str, dict[str, Any]]:
            result = conn.execute(
                schema.production_drafts.update()
                .where(
                    schema.production_drafts.c.id == draft_id,
                    schema.production_drafts.c.project_id == current.project_id,
                    schema.production_drafts.c.revision == expected_revision,
                    schema.production_drafts.c.status == "editable",
                )
                .values(
                    status="archived",
                    revision=schema.production_drafts.c.revision + 1,
                    updated_at=_now(),
                )
            )
            if result.rowcount != 1:
                _raise_update_conflict(conn, actor_id=actor_id, draft_id=draft_id)
            row = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
            return draft_id, _project_draft(row)

        return execute_operation(
            conn,
            actor_id=actor_id,
            project_id=current.project_id,
            operation_key=operation_key,
            kind="archive",
            draft_id=draft_id,
            expected_revision=expected_revision,
            body={},
            mutate=mutate,
        )
    except (OperationConflict, RevisionConflict, DraftImmutable, DraftNotFound):
        raise
    except SQLAlchemyError:
        raise OperationConflict("draft operation could not be completed safely") from None
    except Exception:
        raise OperationConflict("draft operation request is invalid") from None


def duplicate_draft(
    conn,
    *,
    actor_id: str,
    draft_id: str,
    target_project_id: str,
    operation_key: str,
) -> dict[str, Any]:
    try:
        source = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
        _require_member(conn, actor_id=actor_id, project_id=target_project_id)

        def mutate() -> tuple[str, dict[str, Any]]:
            now = _now()
            duplicate_id = str(uuid.uuid4())
            conn.execute(
                schema.production_drafts.insert().values(
                    id=duplicate_id,
                    project_id=target_project_id,
                    created_by_user_id=actor_id,
                    revision=1,
                    status="editable",
                    working_title=source.working_title,
                    stream_key=source.stream_key,
                    brief=source.brief,
                    profile_override=source.profile_override,
                    approval_override=source.approval_override,
                    max_authorized_cost_cents=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            references = conn.execute(
                select(schema.production_draft_references).where(
                    schema.production_draft_references.c.draft_id == draft_id
                )
            ).all()
            for reference in references:
                conn.execute(
                    schema.production_draft_references.insert().values(
                        id=str(uuid.uuid4()),
                        draft_id=duplicate_id,
                        source_kind=reference.source_kind,
                        source_value=reference.source_value,
                        storage_uri=reference.storage_uri,
                        display_name=reference.display_name,
                        media_type=reference.media_type,
                        intended_use=reference.intended_use,
                        rights_status=reference.rights_status,
                        attribution=reference.attribution,
                        restrictions=reference.restrictions,
                        created_at=now,
                        updated_at=now,
                    )
                )
            row = _get_draft(conn, actor_id=actor_id, draft_id=duplicate_id)
            return duplicate_id, _project_draft(row)

        return execute_operation(
            conn,
            actor_id=actor_id,
            project_id=target_project_id,
            operation_key=operation_key,
            kind="duplicate",
            draft_id=draft_id,
            expected_revision=None,
            body={"target_project_id": target_project_id},
            mutate=mutate,
        )
    except (OperationConflict, RevisionConflict, DraftImmutable, DraftNotFound):
        raise
    except SQLAlchemyError:
        raise OperationConflict("draft operation could not be completed safely") from None
    except Exception:
        raise OperationConflict("draft operation request is invalid") from None


def _creator_values(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(key not in _CREATOR_FIELDS for key in value):
        raise OperationConflict("draft operation request is invalid")
    return dict(value)


def _require_member(conn, *, actor_id: str, project_id: str) -> None:
    member = conn.execute(
        select(schema.project_members.c.id).where(
            schema.project_members.c.project_id == project_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if member is None:
        raise DraftNotFound("draft is unavailable")


def _get_draft(conn, *, actor_id: str, draft_id: str):
    row = conn.execute(
        select(schema.production_drafts)
        .join(
            schema.project_members,
            schema.project_members.c.project_id == schema.production_drafts.c.project_id,
        )
        .where(
            schema.production_drafts.c.id == draft_id,
            schema.project_members.c.user_id == actor_id,
        )
    ).first()
    if row is None:
        raise DraftNotFound("draft is unavailable")
    return row


def _raise_update_conflict(conn, *, actor_id: str, draft_id: str) -> None:
    latest = _get_draft(conn, actor_id=actor_id, draft_id=draft_id)
    projected = _project_draft(latest)
    if latest.status != "editable":
        raise DraftImmutable("draft is read-only")
    raise RevisionConflict(projected)


def _project_draft(row) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "revision": row.revision,
        "status": row.status,
        "working_title": row.working_title,
        "stream_key": row.stream_key,
        "brief": row.brief,
        "profile_override": row.profile_override,
        "approval_override": row.approval_override,
        "max_authorized_cost_cents": row.max_authorized_cost_cents,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _iso(value: dt.datetime) -> str:
    return value.isoformat()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


__all__ = [
    "DraftImmutable",
    "DraftNotFound",
    "OperationConflict",
    "RevisionConflict",
    "archive_draft",
    "create_draft",
    "duplicate_draft",
    "update_draft",
]
