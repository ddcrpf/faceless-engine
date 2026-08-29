"""Insert one pinned production after authorization has been verified."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError

from engine import profiles, schema
from engine.audit import write_audit_event
from engine.briefs.start_context import (
    StartFacts,
    StartRevisionConflict,
    StartValidationError,
    member_draft,
)
from engine.briefs.start_operations import (
    operation_result,
    reconcile_uncertain,
    record_followup_operation,
    request_hash,
    require_operation_key,
    result_for_start,
    start_for_draft,
    uncertain_for_draft,
)
from engine.briefs.start_types import StartConflict, StartResult
from engine.profiles.store import intern_effective
from engine.states import State


def materialize_authorized_start(conn, authorization: StartFacts) -> StartResult:
    """Consume verified facts and create topic, video, provenance, and approvals."""
    require_operation_key(authorization.operation_key)
    replay = operation_result(
        conn,
        actor_id=authorization.actor_id,
        project_id=authorization.project_id,
        draft_id=authorization.draft_id,
        operation_key=authorization.operation_key,
        request_hash=authorization.request_hash,
    )
    if replay is not None:
        return replay
    uncertain = uncertain_for_draft(conn, authorization.draft_id)
    if uncertain is not None:
        return reconcile_uncertain(conn, uncertain)

    draft = member_draft(
        conn,
        actor_id=authorization.actor_id,
        draft_id=authorization.draft_id,
        lock=True,
    )
    existing = start_for_draft(conn, authorization.draft_id)
    if existing is not None:
        result = result_for_start(existing)
        _record_followup(conn, authorization, result)
        return result
    _require_current_evidence(conn, draft, authorization)

    try:
        with conn.begin_nested():
            return _insert_start(conn, draft, authorization)
    except IntegrityError:
        existing = start_for_draft(conn, authorization.draft_id)
        if existing is None:
            raise StartConflict("production start could not be committed safely") from None
        result = result_for_start(existing)
        _record_followup(conn, authorization, result)
        return result


def _record_followup(conn, authorization: StartFacts, result: StartResult) -> None:
    record_followup_operation(
        conn,
        actor_id=authorization.actor_id,
        project_id=authorization.project_id,
        draft_id=authorization.draft_id,
        operation_key=authorization.operation_key,
        request_hash=authorization.request_hash,
        result=result,
    )


def _insert_start(conn, draft, authorization: StartFacts) -> StartResult:
    now = _now()
    operation_id = str(uuid.uuid4())
    topic_id = str(uuid.uuid4())
    video_id = str(uuid.uuid4())
    result = StartResult("started", video_id, "queued_for_writing")
    conn.execute(
        schema.draft_operations.insert().values(
            id=operation_id,
            actor_user_id=authorization.actor_id,
            project_id=authorization.project_id,
            operation_key=authorization.operation_key,
            kind="start",
            request_hash=authorization.request_hash,
            state="committed",
            draft_id=authorization.draft_id,
            result=result.as_payload(),
            created_at=now,
        )
    )
    config_id = intern_effective(conn, authorization.config.raw)
    conn.execute(
        schema.topics.insert().values(
            id=topic_id,
            channel_id=authorization.channel_id,
            batch_id=f"creator:{authorization.draft_id}",
            title=_title(authorization.brief_snapshot),
            angle=_angle(authorization.brief_snapshot),
            why_now=authorization.brief_snapshot.get("audience_outcome"),
            form_key=authorization.form_key,
            cost_cents=0,
            created_at=now,
        )
    )
    conn.execute(
        schema.videos.insert().values(
            id=video_id,
            channel_id=authorization.channel_id,
            topic_id=topic_id,
            state=State.TOPIC_APPROVED.value,
            form_key=authorization.form_key,
            profile_override=draft.profile_override or {},
            effective_config_id=config_id,
            stream_key=authorization.stream_key,
            production_draft_id=authorization.draft_id,
            production_brief=authorization.brief_snapshot,
            authorized_cost_cents=authorization.maximum_cost_cents,
            cost_cents=0,
            created_at=now,
            updated_at=now,
        )
    )
    _insert_provenance(conn, authorization, operation_id, video_id, config_id, now)
    _record_creator_approval(conn, authorization, topic_id, video_id, now)
    changed = conn.execute(
        schema.production_drafts.update()
        .where(
            schema.production_drafts.c.id == authorization.draft_id,
            schema.production_drafts.c.revision == authorization.expected_revision,
            schema.production_drafts.c.status == "editable",
        )
        .values(status="started", updated_at=now)
    )
    if changed.rowcount != 1:
        raise IntegrityError("draft start compare-and-set lost", {}, None)
    _audit_start(conn, authorization, video_id)
    return result


def _insert_provenance(conn, authorization, operation_id, video_id, config_id, now):
    conn.execute(
        schema.production_starts.insert().values(
            id=str(uuid.uuid4()),
            draft_id=authorization.draft_id,
            operation_id=operation_id,
            actor_user_id=authorization.actor_id,
            project_id=authorization.project_id,
            draft_revision=authorization.expected_revision,
            stream_key=authorization.stream_key,
            destination_snapshot=authorization.destination_snapshot,
            effective_config_id=config_id,
            cost_preview_id=authorization.cost_preview_id,
            max_authorized_cost_cents=authorization.maximum_cost_cents,
            approval_snapshot=authorization.approval_snapshot,
            rights_snapshot=authorization.rights_snapshot,
            video_id=video_id,
            created_at=now,
        )
    )


def _record_creator_approval(conn, authorization, topic_id, video_id, now):
    conn.execute(
        schema.review_events.insert().values(
            video_id=video_id,
            topic_id=topic_id,
            gate="gate1_topic",
            action="approve",
            note="creator_start",
            from_state=State.TOPIC_PROPOSED.value,
            to_state=State.TOPIC_APPROVED.value,
            created_at=now,
        )
    )


def _audit_start(conn, authorization, video_id):
    write_audit_event(
        conn,
        actor_user_id=authorization.actor_id,
        project_id=authorization.project_id,
        kind="production.started",
        target_type="video",
        target_id=video_id,
        detail={
            "draft_revision": authorization.expected_revision,
            "stream_key": authorization.stream_key,
            "maximum_cost_cents": authorization.maximum_cost_cents,
            "approval": "creator_start",
        },
    )


def _require_current_evidence(conn, draft, authorization: StartFacts) -> None:
    if (
        draft.project_id != authorization.project_id
        or draft.revision != authorization.expected_revision
        or draft.status != "editable"
        or draft.stream_key != authorization.stream_key
    ):
        raise StartRevisionConflict(int(draft.revision))
    current = profiles.resolve_for_draft(
        conn,
        draft.project_id,
        stream_key=draft.stream_key,
        override=draft.profile_override or None,
    )
    if current.content_hash != authorization.config.content_hash:
        raise StartValidationError([])
    digest = request_hash(
        actor_id=authorization.actor_id,
        project_id=authorization.project_id,
        draft_id=authorization.draft_id,
        expected_revision=authorization.expected_revision,
        maximum_cost_cents=authorization.maximum_cost_cents,
    )
    if digest != authorization.request_hash:
        raise StartConflict("start authorization is inconsistent")


def _title(snapshot: dict[str, Any]) -> str:
    title = snapshot.get("working_title") or snapshot.get("core_idea") or "Untitled video"
    return str(title).strip()[:240]


def _angle(snapshot: dict[str, Any]) -> str:
    return str(snapshot.get("angle") or snapshot.get("core_idea") or "Creator brief").strip()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)
