"""Database-backed channel, connection, budget, and form start checks."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from engine import budget, profiles, schema
from engine.briefs.validation import BriefProblem
from engine.profiles.config import EffectiveConfig, ProfileError

_PUBLISH_CAPABILITY = {
    "youtube": "https://www.googleapis.com/auth/youtube.upload",
    "instagram": "instagram_business_content_publish",
}


def resolve_config(conn, draft) -> EffectiveConfig | None:
    try:
        return profiles.resolve_for_draft(
            conn,
            draft.project_id,
            stream_key=draft.stream_key,
            override=draft.profile_override or None,
        )
    except (ProfileError, TypeError, ValueError, KeyError):
        return None


def stream_platform(stream_key: str | None) -> str | None:
    for platform, keys in schema.STREAM_KEYS_BY_PLATFORM.items():
        if stream_key in keys:
            return platform
    return None


def connection(conn, *, project_id: str, channel_id: str | None, stream_key: str | None):
    platform = stream_platform(stream_key)
    credential = None
    if channel_id and platform:
        credential = conn.execute(
            select(schema.channel_credentials).where(
                schema.channel_credentials.c.channel_id == channel_id,
                schema.channel_credentials.c.platform == platform,
            )
        ).first()
    projection = conn.execute(
        select(schema.project_connections).where(
            schema.project_connections.c.project_id == project_id,
            schema.project_connections.c.platform == platform,
        )
    ).first()
    if credential is None:
        return {"project_id": project_id, "platform": platform, "status": "missing"}, False
    metadata = dict(credential.metadata or {})
    projection_metadata = dict(projection.metadata or {}) if projection else {}
    projected_expiry_value = projection_metadata.get("expires_at")
    projected_expiry = utc_datetime(projected_expiry_value)
    projected_expiry_valid = (
        projected_expiry_value is None or projected_expiry is not None
    )
    credential_expiry = utc_datetime(credential.expires_at)
    credential_identity = meaningful(metadata.get("account_id"))
    projected_identity = meaningful(projection.external_account_id) if projection else None
    credential_capabilities = capability_set(credential.scopes)
    projected_capabilities = capability_set(projection.capabilities if projection else None)
    required_capability = _PUBLISH_CAPABILITY.get(platform)
    exact = bool(
        projection
        and projection.status == credential.status == "connected"
        and credential.revoked_at is None
        and projection.verified_at is not None
        and credential.verified_at is not None
        and utc_datetime(projection.verified_at) == utc_datetime(credential.verified_at)
        and projected_identity is not None
        and projected_identity == credential_identity
        and (projection.handle or "") == (metadata.get("account_handle") or "")
        and projected_expiry_valid
        and projected_expiry == credential_expiry
        and projected_capabilities == credential_capabilities
        and required_capability in credential_capabilities
    )
    return (
        {
            "project_id": project_id,
            "platform": credential.platform,
            "status": credential.status if credential.revoked_at is None else "revoked",
            "verified_at": utc_datetime(credential.verified_at),
            "expires_at": credential_expiry,
            "account_id": credential_identity,
            "account_handle": metadata.get("account_handle"),
        },
        exact,
    )


def budget_limits(conn, channel_id: str | None) -> dict[str, Any]:
    if channel_id is None:
        return {"item_limit_cents": None, "remaining_cents": None, "allowed": False}
    resolved = budget.resolve_limits(conn, channel_id)
    spent = budget.month_to_date_cents(conn, channel_id)
    decision = budget.may_start_work(conn, channel_id)
    return {
        "item_limit_cents": resolved.item_cents,
        "remaining_cents": max(0, resolved.monthly_cents - spent),
        "allowed": decision.allowed,
    }


def channel_problem(channel) -> BriefProblem | None:
    if channel is not None and channel.active is True and channel.status == "ready":
        return None
    return BriefProblem(
        code="production.channel_unavailable",
        field="destination",
        message="This project is not ready to produce a video.",
        recovery="Reconnect account",
    )


def form_key(conn, channel_id: str, config: EffectiveConfig, brief: Mapping[str, Any]) -> str:
    requested = brief.get("form_key")
    if isinstance(requested, str) and any(form["key"] == requested for form in config.forms):
        return requested
    recent = (
        conn.execute(
            select(schema.videos.c.form_key)
            .where(schema.videos.c.channel_id == channel_id)
            .order_by(schema.videos.c.created_at.desc())
            .limit(10)
        )
        .scalars()
        .all()
    )
    return profiles.pick_form(config, list(recent))


def safe_destination(value: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        key: value.get(key) for key in ("platform", "account_id", "account_handle", "verified_at")
    }
    if isinstance(result["verified_at"], dt.datetime):
        result["verified_at"] = result["verified_at"].isoformat()
    return result


def cents(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def support_problem() -> BriefProblem:
    return BriefProblem(
        code="production.start_unavailable",
        field="production",
        message="This production cannot start safely right now.",
        recovery="Support required",
    )


def preview_problem() -> BriefProblem:
    return BriefProblem(
        code="preview.invalid",
        field="preview",
        message="Refresh the cost preview before starting.",
        recovery="Refresh preview",
    )


def meaningful(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def capability_set(value: Any) -> frozenset[str]:
    if not isinstance(value, list | tuple):
        return frozenset()
    return frozenset(item.strip() for item in value if isinstance(item, str) and item.strip())


def utc_datetime(value: Any) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, dt.datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)
