"""Membership-scoped, creator-safe production detail projection."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from engine import cost, schema
from engine.authorization_release import authorization_state
from engine.briefs.service import DraftNotFound
from engine.states import GATES, State


def production_detail(conn, *, actor_id: str, video_id: str) -> dict[str, Any]:
    row = conn.execute(
        select(
            schema.videos.c.id,
            schema.videos.c.state,
            schema.videos.c.cost_cents,
            schema.videos.c.hold_reason,
            schema.videos.c.authorized_cost_cents,
            schema.topics.c.title,
            schema.production_starts.c.draft_revision,
            schema.production_starts.c.destination_snapshot,
        )
        .select_from(
            schema.videos.join(schema.topics, schema.videos.c.topic_id == schema.topics.c.id)
            .join(
                schema.production_starts, schema.production_starts.c.video_id == schema.videos.c.id
            )
            .join(schema.channels, schema.channels.c.id == schema.videos.c.channel_id)
            .join(
                schema.project_members,
                schema.project_members.c.project_id == schema.channels.c.project_id,
            )
        )
        .where(schema.videos.c.id == video_id, schema.project_members.c.user_id == actor_id)
    ).first()
    if row is None:
        raise DraftNotFound("production is unavailable")
    try:
        state = State(row.state)
    except ValueError:
        state = State.FAILED
    return {
        "video_id": row.id,
        "title": row.title,
        "status": _creator_status(state),
        "destination": dict(row.destination_snapshot or {}),
        "draft": {"revision": row.draft_revision, "source": "creator_brief"},
        "incurred_cost_cents": round(cost.video_total(conn, row.id)),
        "authorization": authorization_state(row),
        "attention_required": bool(
            row.hold_reason or state in GATES or state in {State.FAILED, State.KILLED}
        ),
    }


def _creator_status(state: State) -> str:
    labels = {
        State.TOPIC_APPROVED: "queued_for_writing",
        State.SCRIPTING: "writing",
        State.FACT_CHECKING: "checking_facts",
        State.SCRIPT_REVIEW: "waiting_for_review",
        State.SCRIPT_REVISING: "revising_script",
        State.SCRIPT_APPROVED: "creating_voice",
        State.VOICING: "creating_voice",
        State.VOICE_REVIEW: "waiting_for_review",
        State.VISUALIZING: "producing_scenes",
        State.RENDERING: "rendering_preview",
        State.RENDER_REVIEW: "waiting_for_review",
        State.SCHEDULED: "ready_to_publish",
        State.PUBLISHING: "publishing",
        State.PUBLISHED: "live",
        State.FAILED: "needs_attention",
        State.KILLED: "needs_attention",
    }
    return labels.get(state, "needs_attention")
