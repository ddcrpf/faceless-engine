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
        State.TAKEDOWN_REQUESTED,
    }
)

TRANSITIONS: dict[State, frozenset[State]] = {
    State.TOPIC_PROPOSED: frozenset(
        {State.TOPIC_APPROVED, State.TOPIC_REJECTED, State.KILLED}
    ),
    State.TOPIC_APPROVED: frozenset({State.SCRIPTING, State.KILLED}),
    State.TOPIC_REJECTED: frozenset(),
    State.SCRIPTING: frozenset({State.FACT_CHECKING, State.FAILED, State.KILLED}),
    State.FACT_CHECKING: frozenset({State.SCRIPT_REVIEW, State.FAILED, State.KILLED}),
    State.SCRIPT_REVIEW: frozenset(
        {State.SCRIPT_APPROVED, State.SCRIPT_REVISING, State.KILLED}
    ),
    State.SCRIPT_REVISING: frozenset(
        {State.FACT_CHECKING, State.SCRIPT_REVIEW, State.FAILED, State.KILLED}
    ),
    State.SCRIPT_APPROVED: frozenset({State.VOICING, State.KILLED}),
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
    State.SCHEDULED: frozenset({State.PUBLISHING, State.KILLED}),
    State.PUBLISHING: frozenset({State.PUBLISHED, State.FAILED, State.KILLED}),
    State.PUBLISHED: frozenset({State.TAKEDOWN_REQUESTED}),
    State.TAKEDOWN_REQUESTED: frozenset({State.TAKEN_DOWN, State.FAILED}),
    State.TAKEN_DOWN: frozenset(),
    # FAILED is resolved by retrying: the tick loop restores `state_before_failure`.
    State.FAILED: frozenset(
        {
            State.SCRIPTING,
            State.FACT_CHECKING,
            State.SCRIPT_REVISING,
            State.VOICING,
            State.VISUALIZING,
            State.RENDERING,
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
