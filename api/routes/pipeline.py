"""Authoritative description of the pipeline shape for frontend consumers."""

from __future__ import annotations

from fastapi import APIRouter

from api.deps import require_current_user
from engine.phases import PHASES
from engine.states import GATES, TERMINAL

router = APIRouter(dependencies=[require_current_user])


@router.get("/pipeline/shape")
def pipeline_shape() -> dict:
    return {
        "phases": PHASES,
        "gates": {state.value: gate for state, gate in GATES.items()},
        "terminal": sorted(state.value for state in TERMINAL),
    }
