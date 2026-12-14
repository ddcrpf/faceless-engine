"""Video state machine.

The state column IS the product surface: the kanban board is a GROUP BY on it,
and the human approval gates are states. Keep it explicit and dumb.
"""

from __future__ import annotations

from enum import Enum


class State(str, Enum):
    # Gate 1 — topic review
    TOPIC_PROPOSED = "topic_proposed"
    TOPIC_APPROVED = "topic_approved"
    TOPIC_REJECTED = "topic_rejected"

    # Script production
    SCRIPTING = "scripting"
    FACT_CHECKING = "fact_checking"

    # Gate 2 — script review (the quality lever)
    SCRIPT_REVIEW = "script_review"
    SCRIPT_REVISING = "script_revising"
    SCRIPT_APPROVED = "script_approved"

    # Asset production
    VOICING = "voicing"
    VOICE_REVIEW = "voice_review"  # Gate 2.5 — hear audio before spending on images
    VISUALIZING = "visualizing"
    RENDERING = "rendering"

    # Gate 3 — optional glance
    RENDER_REVIEW = "render_review"

    # Distribution
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    PUBLISHED = "published"

    # Corrections
    TAKEDOWN_REQUESTED = "takedown_requested"
    TAKEN_DOWN = "taken_down"

    # Exceptions
    FAILED = "failed"
    KILLED = "killed"


#: States where the pipeline waits on a human. These are the actionable
#: columns on the kanban board.
GATES: dict[State, str] = {
    State.TOPIC_PROPOSED: "gate1_topic",
    State.SCRIPT_REVIEW: "gate2_script",
    State.VOICE_REVIEW: "gate2b_voice",
    State.RENDER_REVIEW: "gate3_render",
}

TERMINAL: frozenset[State] = frozenset(
    {State.TOPIC_REJECTED, State.KILLED, State.TAKEN_DOWN}
)

#: States a worker (not a human) is responsible for advancing.
#:
#: Every member MUST have a registered @worker -- tests/test_engine.py asserts
#: it. A member without one is re-claimed on every tick forever: it never fails,
#: never backs off, and because claim() orders by updated_at it sorts first, so
#: it permanently occupies a slot. TAKEDOWN_REQUESTED was in this set with no
#: worker; it is listed under "not yet automated" below until one exists.
WORKER_STATES: frozenset[State] = frozenset(
    {
        State.TOPIC_APPROVED,  # -> scripting
        State.SCRIPTING,
        State.FACT_CHECKING,
        State.SCRIPT_REVISING,
        State.SCRIPT_APPROVED,  # -> voicing
        State.VOICING,
        State.VISUALIZING,
        State.RENDERING,
        State.SCHEDULED,
        State.PUBLISHING,
    }
)


class WorkClass(str, Enum):
    FAST = "fast"
    MEDIA = "media"
    RENDER = "render"
    PUBLISH = "publish"


WORK_CLASS_STATES: dict[WorkClass, frozenset[State]] = {
    WorkClass.FAST: frozenset(
        {
            State.TOPIC_APPROVED,
            State.SCRIPTING,
            State.FACT_CHECKING,
            State.SCRIPT_REVISING,
            State.SCRIPT_APPROVED,
            State.SCHEDULED,
        }
    ),
    WorkClass.MEDIA: frozenset(
        {State.VOICING, State.VISUALIZING}
    ),
    WorkClass.RENDER: frozenset({State.RENDERING}),
    WorkClass.PUBLISH: frozenset({State.PUBLISHING}),
}

#: Reachable states the tick loop deliberately does not drive. A video here
#: waits for a human until the corresponding worker is written. The original design
#: argues for the takedown path; only the schema and the state exist so far,
#: so an operator must currently unpublish by hand.
UNAUTOMATED_STATES: frozenset[State] = frozenset({State.TAKEDOWN_REQUESTED})

TRANSITIONS: dict[State, frozenset[State]] = {
    State.TOPIC_PROPOSED: frozenset(
        {State.TOPIC_APPROVED, State.TOPIC_REJECTED, State.KILLED}
    ),
    # FAILED is required on every worker state, even the pass-through ones.
    # fail() is called from inside tick()'s except handler; if the transition to
    # FAILED is illegal it raises *from the handler*, escaping the whole loop --
    # remaining videos in that pass are skipped, attempts never increments so
    # there is no backoff, and updated_at never changes so the same row sorts
    # first again next pass. One such video wedges the pipeline permanently,
    # showing up only as a recurring "tick pass failed" in the log.
    State.TOPIC_APPROVED: frozenset({State.SCRIPTING, State.FAILED, State.KILLED}),
    State.TOPIC_REJECTED: frozenset(),
    State.SCRIPTING: frozenset({State.FACT_CHECKING, State.FAILED, State.KILLED}),
    State.FACT_CHECKING: frozenset({State.SCRIPT_REVIEW, State.FAILED, State.KILLED}),
    State.SCRIPT_REVIEW: frozenset(
        {State.SCRIPT_APPROVED, State.SCRIPT_REVISING, State.KILLED}
    ),
    State.SCRIPT_REVISING: frozenset(
        {State.FACT_CHECKING, State.SCRIPT_REVIEW, State.FAILED, State.KILLED}
    ),
    State.SCRIPT_APPROVED: frozenset({State.VOICING, State.FAILED, State.KILLED}),
    State.VOICING: frozenset({State.VOICE_REVIEW, State.FAILED, State.KILLED}),
    # Gate 2.5 — operator hears the audio before image generation spend.
    State.VOICE_REVIEW: frozenset({State.VISUALIZING, State.VOICING, State.KILLED}),
    State.VISUALIZING: frozenset({State.RENDERING, State.FAILED, State.KILLED}),
    # Gate 3 is skippable via niche config -> rendering may go straight to scheduled.
    State.RENDERING: frozenset(
        {State.RENDER_REVIEW, State.SCHEDULED, State.FAILED, State.KILLED}
    ),
    State.RENDER_REVIEW: frozenset(
        {
            State.SCHEDULED,
            State.SCRIPT_REVISING,
            State.RENDERING,
            State.VISUALIZING,  # re-visualize: keep voice, regenerate images
            State.VOICING,      # re-voice: start production over
            State.KILLED,
        }
    ),
    State.SCHEDULED: frozenset({State.PUBLISHING, State.FAILED, State.KILLED}),
    State.PUBLISHING: frozenset({State.PUBLISHED, State.FAILED, State.KILLED}),
    State.PUBLISHED: frozenset({State.TAKEDOWN_REQUESTED}),
    State.TAKEDOWN_REQUESTED: frozenset({State.TAKEN_DOWN, State.FAILED}),
    State.TAKEN_DOWN: frozenset(),
    # FAILED is resolved by retrying: retry() restores `state_before_failure`,
    # so this set must contain every state that can reach FAILED. Keep the two
    # in sync -- a state that can fail but cannot be restored is a dead end.
    State.FAILED: frozenset(
        {
            State.TOPIC_APPROVED,
            State.SCRIPTING,
            State.FACT_CHECKING,
            State.SCRIPT_REVISING,
            State.SCRIPT_APPROVED,
            State.VOICING,
            State.VISUALIZING,
            State.RENDERING,
            State.SCHEDULED,
            State.PUBLISHING,
            State.TAKEDOWN_REQUESTED,
            State.KILLED,
        }
    ),
    State.KILLED: frozenset(),
}


class IllegalTransition(Exception):
    def __init__(self, src: State, dst: State) -> None:
        super().__init__(f"illegal transition: {src.value} -> {dst.value}")
        self.src, self.dst = src, dst


def can(src: State, dst: State) -> bool:
    return dst in TRANSITIONS[State(src)]


def assert_can(src: State, dst: State) -> None:
    if not can(src, dst):
        raise IllegalTransition(State(src), State(dst))


def reachable_from(src: State) -> set[State]:
    """All states reachable from `src`. Used by tests to prove no orphans."""
    seen: set[State] = set()
    stack = [State(src)]
    while stack:
        cur = stack.pop()
        for nxt in TRANSITIONS[cur]:
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen
