from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from api import creator_language
from api.deps import CurrentUserDep, require_current_user
from api.project_access import (
    channel_project_or_404,
    project_or_404,
    visible_project_ids,
)
from engine import niche as niche_mod
from engine import preflight, schema
from engine import projects as projects_service
from engine.channel_platforms import (
    PlatformConfigurationError,
    validate_enabled_platforms,
)
from engine.credential_crypto import CredentialKeyError
from engine.credentials import CredentialService, connected_platforms_by_channel
from engine.db import tx
from engine.pipeline import clear_channel_holds
from engine.profiles.importer import import_yaml_as_workspace

router = APIRouter(dependencies=[require_current_user])


class ChannelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=200)
    niche_key: str = Field(min_length=1, max_length=100)
    timezone: str = "UTC"
    weekly_target: int = Field(default=7, ge=1, le=100)
    cadence: dict = Field(default_factory=dict)
    monthly_budget_cents: int | None = Field(default=None, ge=0)
    enabled_platforms: list[str] = Field(default_factory=lambda: ["youtube"])
    # Omitted means "make me one". A channel is never created ownerless.
    project_id: str | None = Field(default=None, min_length=1, max_length=100)


class ChannelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    timezone: str | None = None
    weekly_target: int | None = Field(default=None, ge=1, le=100)
    cadence: dict | None = None
    monthly_budget_cents: int | None = Field(default=None, ge=0)
    enabled_platforms: list[str] | None = None


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    if not slug:
        raise HTTPException(422, "channel id must contain a letter or number")
    return slug


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError:
        raise HTTPException(422, "timezone must be a valid IANA timezone") from None
    return value


# `storage_prefix` is internal storage layout. `platform_accounts` is written
# once as {} at creation and never updated, so anything bound to it is
# permanently blank -- `connected_platforms` is the maintained answer.
_INTERNAL_CHANNEL_FIELDS = {"storage_prefix", "platform_accounts"}


def _serialize(row) -> dict:
    result = {
        key: value
        for key, value in row._mapping.items()
        if key not in _INTERNAL_CHANNEL_FIELDS
    }
    for key, value in result.items():
        if isinstance(value, dt.datetime):
            result[key] = value.isoformat()
    return result


def _serialize_channel(conn, row) -> dict:
    """Single-channel serialization with connected_platforms attached.

    Single-row wrapper around connected_platforms_by_channel so every
    endpoint that returns one channel agrees with the list endpoint on what
    "connected" means, instead of each reinventing the query.
    """
    connected = connected_platforms_by_channel(conn, [row.id])
    return {**_serialize(row), "connected_platforms": connected.get(row.id, [])}


def _channel_or_404(conn, user_id: str, channel_id: str):
    return channel_project_or_404(conn, user_id=user_id, channel_id=channel_id)


def _resolve_project(conn, user_id: str, request: ChannelCreate) -> str:
    """A supplied project must be one the caller belongs to; otherwise make one."""
    if request.project_id:
        return project_or_404(conn, user_id=user_id, project_id=request.project_id).id
    return projects_service.create_project_in(
        conn,
        actor_user_id=user_id,
        display_name=request.display_name,
        platform="instagram" if request.enabled_platforms == ["instagram"] else "youtube",
        timezone=request.timezone,
        monthly_budget_cents=request.monthly_budget_cents,
    )["id"]


def _assert_niche_available(conn, niche_key: str) -> None:
    if conn.execute(
        select(schema.channels.c.id).where(
            schema.channels.c.niche_key == niche_key,
            schema.channels.c.status != "archived",
        )
    ).first():
        raise HTTPException(409, "niche already belongs to a non-archived channel")


@router.get("/channels")
def get_channels(user: CurrentUserDep):
    with tx() as conn:
        rows = conn.execute(
            select(schema.channels).where(
                schema.channels.c.project_id.in_(visible_project_ids(user.id))
            )
        ).all()
        connected = connected_platforms_by_channel(conn, [row.id for row in rows])
    return [
        {**_serialize(row), "connected_platforms": connected.get(row.id, [])}
        for row in rows
    ]


@router.post("/channels", status_code=status.HTTP_201_CREATED)
def create_channel(user: CurrentUserDep, request: ChannelCreate):
    channel_id = _slug(request.id)
    _timezone(request.timezone)
    try:
        cfg = niche_mod.load(request.niche_key)
    except niche_mod.ConfigError as exc:
        raise HTTPException(422, f"invalid niche config: {exc}") from None
    try:
        enabled_platforms = validate_enabled_platforms(
            cfg, request.enabled_platforms
        )
    except PlatformConfigurationError as exc:
        raise HTTPException(422, str(exc)) from None
    values = {
        "id": channel_id, "display_name": request.display_name, "niche_key": cfg.key,
        "active": False, "status": "draft", "timezone": request.timezone,
        "weekly_target": request.weekly_target, "cadence": request.cadence,
        "monthly_budget_cents": request.monthly_budget_cents,
        "storage_prefix": f"channels/{channel_id}", "platform_accounts": {},
        "enabled_platforms": enabled_platforms,
    }
    try:
        with tx() as conn:
            _assert_niche_available(conn, cfg.key)
            values["project_id"] = _resolve_project(conn, user.id, request)
            conn.execute(schema.channels.insert().values(**values))
            # Legacy bridge: bootstrap the workspace profile from the niche
            # YAML when none exists. The import is safe by default and leaves an
            # active profile alone -- the workspace profile is global, so
            # replacing it would re-point every existing channel at this niche's
            # config. Removed with the YAML per the spec's removal condition.
            import_yaml_as_workspace(conn, cfg.key)
            row = _channel_or_404(conn, user.id, channel_id)
            result = _serialize_channel(conn, row)
    except IntegrityError:
        raise HTTPException(409, "channel id already exists") from None
    return result


@router.get("/channels/{channel_id}")
def get_channel(user: CurrentUserDep, channel_id: str):
    with tx() as conn:
        row = _channel_or_404(conn, user.id, channel_id)
        result = _serialize_channel(conn, row)
    try:
        credentials = CredentialService()
        result["credentials"] = {
            platform: credentials.credential_status(channel_id, platform)
            for platform in row.enabled_platforms
        }
    except CredentialKeyError:
        # Encryption keys are deployment configuration. Their absence makes
        # credentials unreadable, not the channel unviewable -- but it must
        # NOT collapse to the same {"youtube": None} shape as "no credential
        # was ever configured": that would report a confident "not connected"
        # when the truth is "we cannot tell". Use a distinct key so callers
        # can't mistake "unreadable" for "absent".
        result["credentials"] = {"available": False}
    result["preflight"] = creator_language.project_preflight(preflight.run(channel_id))
    return result


@router.patch("/channels/{channel_id}")
def update_channel(user: CurrentUserDep, channel_id: str, request: ChannelUpdate):
    values = request.model_dump(exclude_unset=True)
    if "timezone" in values:
        _timezone(values["timezone"])
    with tx() as conn:
        current = _channel_or_404(conn, user.id, channel_id)
        if "enabled_platforms" in values:
            try:
                cfg = niche_mod.load(current.niche_key)
                values["enabled_platforms"] = validate_enabled_platforms(
                    cfg, values["enabled_platforms"]
                )
            except (niche_mod.ConfigError, PlatformConfigurationError) as exc:
                raise HTTPException(422, str(exc)) from None
        values["updated_at"] = dt.datetime.now(dt.timezone.utc)
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == channel_id).values(**values)
        )
        row = _channel_or_404(conn, user.id, channel_id)
        return _serialize_channel(conn, row)


def _set_status(user_id: str, channel_id: str, lifecycle_status: str) -> dict:
    with tx() as conn:
        _channel_or_404(conn, user_id, channel_id)
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == channel_id).values(
                status=lifecycle_status, active=lifecycle_status == "ready",
                updated_at=dt.datetime.now(dt.timezone.utc),
            )
        )
        if lifecycle_status == "ready":
            clear_channel_holds(conn, channel_id, "credential.")
        row = _channel_or_404(conn, user_id, channel_id)
        return _serialize_channel(conn, row)


@router.post("/channels/{channel_id}/activate")
def activate_channel(user: CurrentUserDep, channel_id: str):
    with tx() as conn:
        _channel_or_404(conn, user.id, channel_id)
    # Projected before counting: the number a creator sees must be the number
    # of distinct things they were told about, not the raw internal count.
    blocking = creator_language.project_preflight(
        preflight.errors(preflight.run(channel_id))
    )
    if blocking:
        raise HTTPException(409, {"message": "channel is not ready", "problems": blocking})
    return _set_status(user.id, channel_id, "ready")


@router.post("/channels/{channel_id}/pause")
def pause_channel(user: CurrentUserDep, channel_id: str):
    return _set_status(user.id, channel_id, "paused")


@router.post("/channels/{channel_id}/resume")
def resume_channel(user: CurrentUserDep, channel_id: str):
    return activate_channel(user, channel_id)


@router.post("/channels/{channel_id}/archive")
def archive_channel(user: CurrentUserDep, channel_id: str):
    return _set_status(user.id, channel_id, "archived")


@router.post("/channels/{channel_id}/budget/acknowledge")
def acknowledge_budget(user: CurrentUserDep, channel_id: str):
    from engine import budget_ops

    with tx() as conn:
        _channel_or_404(conn, user.id, channel_id)
        count = budget_ops.acknowledge(conn, channel_id, user_id=user.id)
        return {"acknowledged": count}
