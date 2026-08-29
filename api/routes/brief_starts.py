"""Creator-safe production start, reconciliation, and detail routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from api.deps import CurrentUserDep, require_current_user
from engine.briefs.service import DraftNotFound
from engine.briefs.start import (
    StartConflict,
    StartRetryable,
    StartRevisionConflict,
    StartValidationError,
    get_start_outcome,
    production_detail,
    start_production,
)
from engine.db import engine, tx

router = APIRouter(dependencies=[require_current_user])


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1)
    maximum_cost_cents: int = Field(ge=0)


def _key(value: str) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > 200:
        raise HTTPException(422, "A valid operation key is required.")
    return normalized


def _problems(exc: StartValidationError) -> list[dict[str, str]]:
    if not exc.problems:
        return [
            {
                "code": "production.start_unavailable",
                "field": "production",
                "message": "This production cannot start safely right now.",
                "recovery": "Support required",
            }
        ]
    return [
        {
            "code": problem.code,
            "field": problem.field,
            "message": problem.message,
            "recovery": problem.recovery,
        }
        for problem in exc.problems
    ]


def _category(exc: StartValidationError) -> str:
    codes = {problem.code for problem in exc.problems}
    categories = (
        ("reconnect_account", ("destination.account_", "production.channel_")),
        ("review_source_rights", ("references.",)),
        ("refresh_preview", ("preview.",)),
        ("adjust_cost", ("cost.", "budget.")),
        (
            "selection_unavailable",
            (
                "destination.stream_",
                "profile.",
                "media.",
                "voice.language_unsupported",
                "captions.configuration_invalid",
                "music.configuration_invalid",
                "production.recipe_unsupported",
            ),
        ),
    )
    for category, prefixes in categories:
        if any(code.startswith(prefixes) for code in codes):
            return category
    return "support_required" if not codes else "fix_the_brief"


@router.post("/drafts/{draft_id}/start")
def start_draft(
    user: CurrentUserDep,
    draft_id: str,
    body: StartBody,
    operation_key: Annotated[str, Header(alias="Idempotency-Key")],
):
    try:
        with engine().connect() as conn:
            result = start_production(
                conn,
                actor_id=user.id,
                draft_id=draft_id,
                expected_revision=body.expected_revision,
                operation_key=_key(operation_key),
                maximum_cost_cents=body.maximum_cost_cents,
            )
    except DraftNotFound as exc:
        raise HTTPException(404, "draft not found") from exc
    except StartRevisionConflict as exc:
        raise HTTPException(
            409,
            {
                "category": "draft_changed_elsewhere",
                "latest_revision": exc.latest_revision,
            },
        ) from exc
    except StartRetryable as exc:
        raise HTTPException(409, {"category": "try_again_safely"}) from exc
    except StartConflict as exc:
        raise HTTPException(409, {"category": "start_conflict"}) from exc
    except StartValidationError as exc:
        raise HTTPException(
            422,
            {"category": _category(exc), "problems": _problems(exc)},
        ) from exc
    status = 202 if result.outcome == "checking_outcome" else 201
    return JSONResponse(status_code=status, content=result.as_payload())


@router.get("/draft-starts/{operation_key}")
def start_outcome(user: CurrentUserDep, operation_key: str):
    try:
        with tx() as conn:
            result = get_start_outcome(conn, actor_id=user.id, operation_key=_key(operation_key))
    except DraftNotFound as exc:
        raise HTTPException(404, "start outcome not found") from exc
    except StartConflict as exc:
        raise HTTPException(409, {"category": "checking_outcome"}) from exc
    if result.outcome == "retry_safe":
        return JSONResponse(
            status_code=409,
            content={"detail": {"category": "try_again_safely"}},
        )
    status = 202 if result.outcome == "checking_outcome" else 200
    return JSONResponse(status_code=status, content=result.as_payload())


@router.get("/productions/{video_id}")
def read_production(user: CurrentUserDep, video_id: str):
    try:
        with tx() as conn:
            return production_detail(conn, actor_id=user.id, video_id=video_id)
    except DraftNotFound as exc:
        raise HTTPException(404, "production not found") from exc
