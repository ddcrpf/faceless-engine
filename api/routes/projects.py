"""Project, membership, invitation, and stream endpoints.

Authorization is never decided here: every handler resolves the project through
`api.project_access` first, so a non-member sees a 404 before any project data
is read or written.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import project_or_404
from engine import projects as projects_service
from engine import schema
from engine.credentials import project_connection_summaries
from engine.db import tx

router = APIRouter(dependencies=[require_current_user])


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=200)
    platform: Literal["instagram", "youtube"]
    timezone: str = Field(default="UTC", min_length=1, max_length=100)
    monthly_budget_cents: int | None = Field(default=None, ge=0)


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=320)


class StreamUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def _iso(mapping: dict) -> dict:
    return {
        key: value.isoformat() if isinstance(value, dt.datetime) else value
        for key, value in mapping.items()
    }


def _serialize(row) -> dict:
    return _iso(dict(row._mapping))


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError:
        raise HTTPException(422, "timezone must be a valid IANA timezone") from None
    return value


def _streams(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        select(schema.project_streams)
        .where(schema.project_streams.c.project_id == project_id)
        .order_by(schema.project_streams.c.key)
    ).all()
    # `available` says whether this format can be produced at all, which is a
    # different question from whether the creator has it switched on. Without
    # it a surface can only render a toggle that fails when used.
    return [
        {
            **_serialize(row),
            "available": row.key in schema.PRODUCIBLE_STREAM_KEYS,
        }
        for row in rows
    ]


@router.get("/me")
def me(user: CurrentUserDep) -> dict:
    return {"id": user.id, "email": user.email, "display_name": user.display_name}


@router.get("/projects")
def list_projects(user: CurrentUserDep) -> list[dict]:
    return [_iso(project) for project in projects_service.list_projects_for_user(user.id)]


@router.post("/projects", status_code=status.HTTP_201_CREATED)
def create_project(user: CurrentUserDep, request: ProjectCreate) -> dict:
    _timezone(request.timezone)
    try:
        project = projects_service.create_project(
            actor_user_id=user.id,
            display_name=request.display_name,
            platform=request.platform,
            timezone=request.timezone,
            monthly_budget_cents=request.monthly_budget_cents,
        )
    except projects_service.ProjectValidationError as exc:
        raise HTTPException(422, str(exc)) from None
    return _iso(project)


@router.get("/projects/{project_id}")
def get_project(user: CurrentUserDep, project_id: str) -> dict:
    with tx() as conn:
        project = project_or_404(conn, user_id=user.id, project_id=project_id)
        connection = project_connection_summaries(conn, [project_id]).get(project_id)
        return {
            **_serialize(project),
            "connection": connection,
            "streams": _streams(conn, project_id),
        }


@router.get("/projects/{project_id}/members")
def list_members(user: CurrentUserDep, project_id: str) -> list[dict]:
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        rows = conn.execute(
            select(
                schema.project_members.c.user_id,
                schema.project_members.c.invited_by_user_id,
                schema.project_members.c.joined_at,
                schema.users.c.email,
                schema.users.c.display_name,
            )
            .select_from(
                schema.project_members.join(
                    schema.users, schema.users.c.id == schema.project_members.c.user_id
                )
            )
            .where(schema.project_members.c.project_id == project_id)
            .order_by(schema.project_members.c.joined_at)
        ).all()
    return [_serialize(row) for row in rows]


@router.get("/projects/{project_id}/invitations")
def list_invitations(user: CurrentUserDep, project_id: str) -> list[dict]:
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        rows = conn.execute(
            select(schema.project_invitations)
            .where(
                schema.project_invitations.c.project_id == project_id,
                schema.project_invitations.c.state == "pending",
            )
            .order_by(schema.project_invitations.c.created_at)
        ).all()
    return [_serialize(row) for row in rows]


@router.post("/projects/{project_id}/invitations", status_code=status.HTTP_201_CREATED)
def create_invitation(
    user: CurrentUserDep, project_id: str, request: InvitationCreate
) -> dict:
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
    try:
        invitation = projects_service.invite_project_member(
            actor_user_id=user.id, project_id=project_id, email=request.email
        )
    except projects_service.ProjectAccessDenied:
        raise HTTPException(404, "project not found") from None
    except projects_service.ProjectValidationError as exc:
        raise HTTPException(422, str(exc)) from None
    # An invitation is email-bound; there is no acceptance token to hand back.
    return _iso(invitation)


@router.get("/projects/{project_id}/streams")
def list_streams(user: CurrentUserDep, project_id: str) -> list[dict]:
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        return _streams(conn, project_id)


@router.patch("/projects/{project_id}/streams/{stream_key}")
def update_stream(
    user: CurrentUserDep, project_id: str, stream_key: str, request: StreamUpdate
) -> dict:
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
    try:
        stream = projects_service.set_stream_enabled(
            actor_user_id=user.id,
            project_id=project_id,
            key=stream_key,
            enabled=request.enabled,
        )
    except projects_service.ProjectAccessDenied:
        raise HTTPException(404, "project not found") from None
    except projects_service.ProjectValidationError as exc:
        raise HTTPException(422, str(exc)) from None
    return {
        **_iso(stream),
        "available": stream["key"] in schema.PRODUCIBLE_STREAM_KEYS,
    }
