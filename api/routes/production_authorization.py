"""Authorizing more money for one held production.

One route, one decision, and the same membership boundary the rest of the API
uses: a non-member gets the not-found a stranger gets, never a 403 that would
confirm the production exists.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from api.deps import CurrentUserDep, require_current_user
from engine.authorization_release import (
    AuthorizationNotFound,
    AuthorizationRefused,
    AuthorizationStale,
    adjust_authorization,
)
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])

_CENTS = Field(ge=0, le=100_000_000)


class AdjustAuthorizationRequest(BaseModel):
    """Compare-and-set: the operator states the figure they were looking at."""

    model_config = ConfigDict(extra="forbid")

    current_maximum_cents: int | None = Field(default=None, ge=0, le=100_000_000)
    new_maximum_cents: int = _CENTS


@router.post("/productions/{video_id}/authorization")
def adjust(user: CurrentUserDep, video_id: str, request: AdjustAuthorizationRequest):
    try:
        with tx() as conn:
            return adjust_authorization(
                conn,
                actor_id=user.id,
                video_id=video_id,
                current_maximum_cents=request.current_maximum_cents,
                new_maximum_cents=request.new_maximum_cents,
            )
    except AuthorizationNotFound:
        raise HTTPException(404, "production not found") from None
    except AuthorizationStale as exc:
        raise HTTPException(
            409,
            {
                "category": "authorization_changed",
                "maximum_cents": exc.current_cents,
            },
        ) from None
    except AuthorizationRefused:
        raise HTTPException(
            422,
            {
                "category": "adjust_cost",
                "message": "A new maximum has to be higher than the current one.",
            },
        ) from None
