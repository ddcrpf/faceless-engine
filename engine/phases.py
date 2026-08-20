"""Single source of truth for the state-to-phase grouping.

Several frontend .tsx files each hand-maintained their own copy of this
mapping and drifted (one matched against state names that no longer exist).
This module becomes what the API serves so those copies can be deleted.

Phase and terminality are ORTHOGONAL axes, not the same thing. Phase
describes where a video is displayed to a human (which board column);
`engine.states.TERMINAL` describes whether a video can still transition.
`taken_down` sits in the `published` phase (that's where you'd look for it)
and is also terminal. `killed` sits in `archived` and is also terminal.
Don't conflate the two -- a state's phase says nothing about whether work
on it is done.
"""

from __future__ import annotations

from typing import TypedDict

from engine.states import State


class Phase(TypedDict):
    key: str
    label: str
    states: list[str]


PHASES: list[Phase] = [
    {
        "key": "ideas",
        "label": "Ideas",
        "states": [State.TOPIC_PROPOSED.value, State.TOPIC_APPROVED.value],
    },
    {
        "key": "writing",
        "label": "Writing",
        "states": [
            State.SCRIPTING.value,
            State.FACT_CHECKING.value,
            State.SCRIPT_REVIEW.value,
            State.SCRIPT_REVISING.value,
        ],
    },
    {
        "key": "production",
        "label": "Production",
        "states": [
            State.SCRIPT_APPROVED.value,
            State.VOICING.value,
            State.VOICE_REVIEW.value,
            State.VISUALIZING.value,
            State.RENDERING.value,
        ],
    },
    {
        "key": "ready",
        "label": "Ready to Publish",
        "states": [State.RENDER_REVIEW.value, State.SCHEDULED.value, State.PUBLISHING.value],
    },
    {
        "key": "published",
        "label": "Published",
        "states": [
            State.PUBLISHED.value,
            State.TAKEDOWN_REQUESTED.value,
            State.TAKEN_DOWN.value,
        ],
    },
    {
        "key": "attention",
        "label": "Needs Attention",
        "states": [State.FAILED.value],
    },
    {
        "key": "archived",
        "label": "Archived",
        "states": [State.TOPIC_REJECTED.value, State.KILLED.value],
    },
]

#: Reverse lookup, built once at import time.
_STATE_TO_PHASE: dict[str, str] = {
    state: phase["key"] for phase in PHASES for state in phase["states"]
}


def phase_of(state: str) -> str:
    return _STATE_TO_PHASE[state]
