from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import desc, select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import video_project_or_404, visible_channel_ids
from engine import budget, pipeline, schema, storage
from engine.db import tx
from engine.states import State
from engine.workers import factcheck
from engine.workers import script as script_worker

router = APIRouter(dependencies=[require_current_user])

_SKELETON_SKIP = [
    State.TOPIC_PROPOSED.value, State.SCRIPTING.value,
    State.FACT_CHECKING.value, State.SCRIPT_REVIEW.value,
    State.TOPIC_REJECTED.value, State.KILLED.value,
]


def _serialize(row) -> dict:
    d = dict(row._mapping)
    for k, v in d.items():
        if isinstance(v, dt.datetime):
            d[k] = v.isoformat()
    return d


@router.get("/gate/1")
def gate1(user: CurrentUserDep):
    v, t = schema.videos, schema.topics
    with tx() as conn:
        rows = conn.execute(
            select(
                v.c.id, v.c.form_key, v.c.cost_cents, v.c.created_at,
                t.c.title, t.c.angle, t.c.why_now,
            )
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(
                v.c.state == State.TOPIC_PROPOSED.value,
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(v.c.created_at)
        ).all()
    return [_serialize(r) for r in rows]


@router.get("/gate/2")
def gate2(user: CurrentUserDep):
    v, t, sv_table, fc_table = (
        schema.videos, schema.topics, schema.script_versions, schema.fact_checks
    )
    with tx() as conn:
        video_rows = conn.execute(
            select(
                v.c.id, v.c.form_key, v.c.cost_cents, v.c.created_at,
                t.c.title, t.c.angle, t.c.why_now,
            )
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(
                v.c.state == State.SCRIPT_REVIEW.value,
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(v.c.created_at)
        ).all()

        videos_out = []
        for row in video_rows:
            sv = conn.execute(
                select(sv_table).where(sv_table.c.video_id == row.id)
                .order_by(desc(sv_table.c.n)).limit(1)
            ).first()
            claims = []
            blocking = 0
            if sv:
                claims = [
                    _serialize(c) for c in conn.execute(
                        select(fc_table).where(fc_table.c.script_version_id == sv.id)
                    ).all()
                ]
                blocking = factcheck.blocking_count(int(sv.id))
            entry = _serialize(row)
            entry["script"] = _serialize(sv) if sv else None
            entry["fact_checks"] = claims
            entry["blocking_count"] = blocking
            videos_out.append(entry)

        # Recent approved skeletons for the variety check.
        skel_vids = conn.execute(
            select(v.c.id, v.c.form_key, t.c.title)
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(
                v.c.state.notin_(_SKELETON_SKIP),
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(desc(v.c.updated_at)).limit(5)
        ).all()
        skeletons = []
        for srow in skel_vids:
            sv = conn.execute(
                select(sv_table.c.hook, sv_table.c.beats, sv_table.c.word_count)
                .where(sv_table.c.video_id == srow.id)
                .order_by(desc(sv_table.c.n)).limit(1)
            ).first()
            entry = {"id": srow.id, "form_key": srow.form_key, "title": srow.title}
            if sv:
                entry["hook"] = sv.hook
                entry["beats"] = sv.beats
                entry["word_count"] = sv.word_count
            skeletons.append(entry)

    return {"videos": videos_out, "skeletons": skeletons}


@router.get("/gate/25")
def gate25(user: CurrentUserDep):
    v, t, a = schema.videos, schema.topics, schema.assets
    with tx() as conn:
        rows = conn.execute(
            select(
                v.c.id, v.c.form_key, v.c.cost_cents, v.c.created_at,
                t.c.title, t.c.angle, t.c.why_now,
            )
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(
                v.c.state == State.VOICE_REVIEW.value,
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(v.c.created_at)
        ).all()
        out = []
        for row in rows:
            voice = conn.execute(
                select(a.c.uri)
                .where(a.c.video_id == row.id, a.c.kind == "voice")
                .order_by(desc(a.c.created_at)).limit(1)
            ).first()
            entry = _serialize(row)
            if voice:
                try:
                    entry["audio_url"] = storage.presigned_url(voice[0])
                except Exception:
                    entry["audio_url"] = None
            else:
                entry["audio_url"] = None
            out.append(entry)
    return out


@router.get("/gate/3")
def gate3(user: CurrentUserDep):
    v, t, a = schema.videos, schema.topics, schema.assets
    with tx() as conn:
        rows = conn.execute(
            select(
                v.c.id, v.c.form_key, v.c.cost_cents, v.c.created_at,
                t.c.title, t.c.angle, t.c.why_now,
            )
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(
                v.c.state == State.RENDER_REVIEW.value,
                v.c.channel_id.in_(visible_channel_ids(user.id)),
            )
            .order_by(v.c.created_at)
        ).all()
        out = []
        for row in rows:
            render = conn.execute(
                select(a.c.uri)
                .where(a.c.video_id == row.id, a.c.kind == "render")
                .order_by(desc(a.c.created_at)).limit(1)
            ).first()
            entry = _serialize(row)
            if render:
                try:
                    entry["video_url"] = storage.presigned_url(render[0])
                except Exception:
                    entry["video_url"] = None
            else:
                entry["video_url"] = None
            out.append(entry)
    return out


class GateActionBody(BaseModel):
    action: str
    note: str | None = None
    edited_script: str | None = None
    seconds: int | None = None


@router.post("/videos/{video_id}/gate-action")
def gate_action(user: CurrentUserDep, video_id: str, body: GateActionBody):
    # Capture src_state before calling gate_action to detect the SCRIPT_REVIEW case.
    with tx() as conn:
        video = video_project_or_404(conn, user_id=user.id, video_id=video_id)
    src_state = State(video.state)
    try:
        dst = pipeline.gate_action(
            video_id,
            body.action,
            note=body.note,
            seconds=body.seconds,
            edited_script=body.edited_script,
        )
    except budget.BudgetExceeded as exc:
        decision = exc.decision
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": decision.reason_code,
                "spent_cents": decision.spent_cents,
                "limit_cents": decision.limit_cents,
            },
        ) from exc
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if body.action == "approve" and src_state == State.SCRIPT_REVIEW and body.edited_script:
        script_worker.promote_to_examples(video_id)

    return {"new_state": dst.value}
