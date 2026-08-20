from engine.phases import PHASES, phase_of
from engine.states import State


def test_every_state_belongs_to_exactly_one_phase():
    seen = [s for p in PHASES for s in p["states"]]
    assert sorted(seen) == sorted(s.value for s in State)
    assert len(seen) == len(set(seen)), "a state appears in two phases"


def test_phase_of_known_state():
    assert phase_of(State.VISUALIZING.value) == "production"
