"""When a checkpoint may advance without a person, and when it may not.

Three creator-facing behaviours reach this module: human approval, conditional
automatic approval, and trusted automatic approval. Only the first two are
distinguishable today, and neither can advance a checkpoint that has no judge
behind it.

The rule that matters: an automatic policy is permission to act on evidence,
not permission to skip looking for it. Script review has an independent
fact-check, so a policy may advance it when that check found nothing blocking.
Voice review and render review have no implemented judge, so "trusted" there
would mean nobody looked at all -- they park for a person whatever the policy
says.

Rights, factual, quality, account, cost, and publication holds override every
automatic policy. Every automatic decision writes an append-only audit event.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from engine import budget, schema
from engine.audit import write_audit_event
from engine.pipeline import record_review, transition
from engine.states import State

__all__ = [
    "AUTOMATIC_BEHAVIOURS",
    "IMPLEMENTED_JUDGES",
    "effective_policy",
    "maybe_auto_advance",
]

AUTOMATIC_BEHAVIOURS = frozenset({"conditional", "trusted"})

#: Checkpoints with something that can actually judge the work. Voice and
#: render are deliberately absent: no automatic judge exists for either.
IMPLEMENTED_JUDGES = frozenset({"script"})

_ADVANCE = {
    "script": (State.SCRIPT_REVIEW, State.SCRIPT_APPROVED, "gate2_script"),
}


def effective_policy(conn, video_id: str) -> dict[str, str]:
    """The approval policy captured when this production started.

    A production with no captured policy -- anything that did not come from a
    creator brief -- is entirely human. Absence is never permission.
    """
    snapshot = conn.execute(
        select(schema.production_starts.c.approval_snapshot).where(
            schema.production_starts.c.video_id == video_id
        )
    ).scalar()
    policy = (snapshot or {}).get("policy") if isinstance(snapshot, Mapping) else None
    if not isinstance(policy, Mapping):
        return {}
    return {
        str(key): str(value)
        for key, value in policy.items()
        if isinstance(value, str)
    }


def _rights_are_unresolved(conn, video_id: str) -> bool:
    snapshot = conn.execute(
        select(schema.production_starts.c.rights_snapshot).where(
            schema.production_starts.c.video_id == video_id
        )
    ).scalar()
    if not isinstance(snapshot, Mapping):
        return False
    for reference in snapshot.get("references") or []:
        if not isinstance(reference, Mapping):
            continue
        if reference.get("rights_review_required"):
            return True
    return False


def _account_is_unverified(conn, video_id: str) -> bool:
    snapshot = conn.execute(
        select(schema.production_starts.c.destination_snapshot).where(
            schema.production_starts.c.video_id == video_id
        )
    ).scalar()
    if not isinstance(snapshot, Mapping):
        return False
    return not snapshot.get("verified_at") or not snapshot.get("account_id")


def _blocked(conn, video_id: str) -> bool:
    """Any hold that outranks an automatic policy."""
    row = conn.execute(
        select(schema.videos.c.channel_id, schema.videos.c.hold_reason).where(
            schema.videos.c.id == video_id
        )
    ).one()
    if row.hold_reason is not None:
        return True
    if not budget.may_start_work(conn, row.channel_id).allowed:
        return True
    return _rights_are_unresolved(conn, video_id) or _account_is_unverified(
        conn, video_id
    )


def _affirmative(gate: str, evidence: Mapping[str, Any]) -> bool:
    """Real evidence that the work passed, not merely the absence of a complaint."""
    if gate != "script":
        return False
    checked = evidence.get("claims_checked")
    blocking = evidence.get("blocking_claims")
    if not isinstance(checked, int) or not isinstance(blocking, int):
        return False
    return checked > 0 and blocking == 0


def maybe_auto_advance(
    conn, video_id: str, gate: str, evidence: Mapping[str, Any] | None = None
) -> bool:
    """Advance one checkpoint automatically, or leave it for a person.

    Returns whether it advanced. Every advance writes a review event and an
    append-only audit event, so an automatic decision is as traceable as a
    human one.
    """
    evidence = dict(evidence or {})
    if gate not in IMPLEMENTED_JUDGES or gate not in _ADVANCE:
        return False

    behaviour = effective_policy(conn, video_id).get(gate, "human")
    if behaviour not in AUTOMATIC_BEHAVIOURS:
        return False
    if _blocked(conn, video_id) or not _affirmative(gate, evidence):
        return False

    src, dst, gate_name = _ADVANCE[gate]
    state = conn.execute(
        select(schema.videos.c.state).where(schema.videos.c.id == video_id)
    ).scalar_one()
    if State(state) is not src:
        return False

    transition(conn, video_id, dst)
    record_review(
        conn,
        gate=gate_name,
        action="approve",
        video_id=video_id,
        note="automatic_approval",
        from_state=src.value,
        to_state=dst.value,
    )
    project_id = conn.execute(
        select(schema.channels.c.project_id)
        .select_from(
            schema.videos.join(
                schema.channels, schema.videos.c.channel_id == schema.channels.c.id
            )
        )
        .where(schema.videos.c.id == video_id)
    ).scalar()
    write_audit_event(
        conn,
        actor_user_id=None,
        project_id=project_id,
        kind="production.auto_approved",
        target_type="video",
        target_id=video_id,
        detail={"gate": gate, "behaviour": behaviour, "evidence": evidence},
    )
    return True
