from __future__ import annotations

import datetime as dt

from fastapi import APIRouter
from sqlalchemy import func, select

from api import creator_language
from api.deps import CurrentUserDep, require_current_user
from api.project_access import visible_channel_ids
from engine import profiles, schema
from engine.credentials import connected_platforms_by_channel
from engine.db import tx
from engine.phases import phase_of
from engine.stage_stats import classify, medians, next_gate_estimate
from engine.states import State

router = APIRouter(dependencies=[require_current_user])

_SKIP = {State.TOPIC_REJECTED.value, State.KILLED.value}


# Selected because `classify` and the stopped-reason projection need them, but
# they never leave the process. A lease is worker fencing, which AGENTS.md
# forbids serializing over a runtime API. `last_error` is
# f"{type(exc).__name__}: {exc}" from pipeline.tick and can carry a provider URL
# with its query string.
# `hold_reason` is an internal code superseded by the mapped `blocked_reason`.
_INTERNAL_FIELDS = {"lease_expires_at", "last_error", "hold_reason"}


def _serialize(row) -> dict:
    d = {k: v for k, v in row._mapping.items() if k not in _INTERNAL_FIELDS}
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/board")
def get_board(user: CurrentUserDep):
    """Kanban counts, scoped to the caller's projects.

    Deliberately not `pipeline.board()`: that counts every video in the
    database, which is right for the CLI and wrong for a multi-project API.
    """
    v = schema.videos
    with tx() as conn:
        rows = conn.execute(
            select(v.c.state, func.count())
            .where(v.c.channel_id.in_(visible_channel_ids(user.id)))
            .group_by(v.c.state)
        ).all()
    counts = {state.value: 0 for state in State}
    counts.update({row[0]: int(row[1]) for row in rows})
    return {"counts": counts}


@router.get("/videos")
def get_videos(user: CurrentUserDep):
    v, t, c, w = schema.videos, schema.topics, schema.channels, schema.worker_runs
    with tx() as conn:
        rows = conn.execute(
            select(
                v.c.id, v.c.state, v.c.form_key, v.c.channel_id,
                v.c.updated_at, v.c.cost_cents, v.c.attempts, v.c.last_error,
                v.c.next_attempt_at, v.c.hold_reason, v.c.lease_expires_at,
                t.c.title,
                c.c.display_name.label("channel_name"),
            )
            .select_from(v.join(t, v.c.topic_id == t.c.id).join(c, v.c.channel_id == c.c.id))
            .where(
                v.c.state.notin_(_SKIP),
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(v.c.updated_at.desc())
        ).all()
        connected = connected_platforms_by_channel(conn, {r.channel_id for r in rows})
        stats = medians(conn.execute(
            select(w.c.worker, w.c.duration_ms).where(w.c.ok.is_(True))
        ).all())

    gate3_required: dict[str, bool] = {}
    response = []
    for row in rows:
        health = classify(row)
        if health == "working":
            if row.channel_id not in gate3_required:
                gate3_required[row.channel_id] = profiles.resolve_for_channel(
                    row.channel_id
                ).gate3_required
            updated_at = row.updated_at
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=dt.timezone.utc)
            elapsed_s = max(0.0, (dt.datetime.now(dt.timezone.utc) - updated_at).total_seconds())
            estimate = next_gate_estimate(
                row.state,
                stats,
                elapsed_s=elapsed_s,
                gate3_required=gate3_required[row.channel_id],
            )
        else:
            estimate = None
        response.append({
            **_serialize(row),
            "connected_platforms": connected.get(row.channel_id, []),
            "phase": phase_of(row.state),
            "health": health,
            "blocked_reason": (
                creator_language.stopped_reason(row.hold_reason, row.attempts)
                if health in ("blocked", "held")
                else None
            ),
            "next_gate": estimate.next_gate if estimate else None,
            "eta_seconds": estimate.seconds if estimate else None,
            "eta_confidence": estimate.confidence if estimate else "none",
        })
    return response
