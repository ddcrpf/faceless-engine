"""Check a channel can actually run, before you spend anything on it.

Every requirement in this system used to fail lazily: a missing env var
surfaced as a KeyError inside a worker, hours after deploy, attributed to one
unlucky video. DATABASE_URL was worse -- unset, it silently fell back to a
local SQLite file, so a container came up healthy against an empty database and
reported zeros.

    engine preflight --channel hist-en

Checks are grouped by what they protect. Nothing here mutates anything, and it
never touches a paid API -- credentials are checked for presence, not validity,
because validating them costs money and quota.
"""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass

from sqlalchemy import select

from engine import profiles, schema, spend
from engine.channel_platforms import (
    PlatformConfigurationError,
    validate_enabled_platforms,
)
from engine.db import tx, url


@dataclass(frozen=True)
class Problem:
    severity: str  # "error" blocks a live run; "warning" is worth knowing
    where: str
    message: str
    # Stable identifier for the condition. `message` is an operator diagnostic
    # and names environment variables, paths, and provider errors, so the API
    # projects this instead of forwarding the text. Matching on message strings
    # would break the moment the wording changed.
    code: str = ""

    def __str__(self) -> str:
        mark = "ERROR" if self.severity == "error" else "warn "
        return f"[{mark}] {self.where}: {self.message}"


def _env(
    problems: list[Problem], name: str, *, where: str, code: str, hint: str = ""
) -> str | None:
    value = os.environ.get(name)
    if not value:
        problems.append(
            Problem("error", where, f"{name} is not set{hint and ' -- ' + hint}", code)
        )
        return None
    return value


def check_database(problems: list[Problem]) -> None:
    if not os.environ.get("DATABASE_URL"):
        problems.append(Problem(
            "error", "database",
            "DATABASE_URL is not set, so this process is using the local SQLite "
            f"fallback ({url()}). In a container that is an empty database that "
            "looks healthy and reports zeros.",
            "database.unset",
        ))
    try:
        from engine import db

        db.assert_schema_ready()
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        problems.append(Problem("error", "database", str(exc), "database.unavailable"))


def check_storage(problems: list[Problem]) -> None:
    for var in ("STORAGE_ENDPOINT_URL", "STORAGE_ACCESS_KEY", "STORAGE_SECRET_KEY"):
        _env(problems, var, where="storage", code="storage.not_configured")

    public = os.environ.get("STORAGE_PUBLIC_URL") or os.environ.get("STORAGE_ENDPOINT_URL")
    if public and _looks_internal(public):
        problems.append(Problem(
            "error", "storage",
            f"STORAGE_PUBLIC_URL resolves to an internal address ({public}). "
            "Instagram fetches the render from this URL over the public "
            "internet; it will fail ~200s into publishing with an opaque error.",
            "storage.not_reachable",
        ))


def _looks_internal(u: str) -> bool:
    lowered = u.lower()
    return any(
        marker in lowered
        for marker in ("localhost", "127.0.0.1", "://minio", "://storage:", ".internal", "0.0.0.0")
    )


def check_providers(problems: list[Problem]) -> None:
    _env(problems, "ANTHROPIC_API_KEY", where="anthropic", code="provider.not_configured")
    _env(problems, "ELEVENLABS_API_KEY", where="elevenlabs", code="provider.not_configured")
    _env(problems, "REPLICATE_API_KEY", where="replicate", code="provider.not_configured",
         hint="note the exact casing; REPLICATE_API_KEY, not Replicate_API_KEY")


def check_publishing(
    problems: list[Problem], channel_id: str, platforms: list[str]
) -> None:
    if "youtube" in platforms:
        with tx() as conn:
            credential = conn.execute(
                select(
                    schema.channel_credentials.c.status,
                    schema.channel_credentials.c.verified_at,
                ).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == "youtube",
                )
            ).first()
        if credential is None:
            problems.append(
                Problem(
                    "error", "youtube",
                    "channel has no connected YouTube credential",
                    "youtube.not_connected",
                )
            )
        elif credential.status != "connected":
            problems.append(
                Problem(
                    "error",
                    "youtube",
                    f"channel YouTube credential status is {credential.status}",
                    "youtube.not_connected",
                )
            )
        elif credential.verified_at is None:
            problems.append(
                Problem(
                    "error", "youtube",
                    "channel YouTube identity is not verified",
                    "youtube.not_verified",
                )
            )
    if "instagram" in platforms:
        with tx() as conn:
            credential = conn.execute(
                select(
                    schema.channel_credentials.c.status,
                    schema.channel_credentials.c.verified_at,
                    schema.channel_credentials.c.expires_at,
                ).where(
                    schema.channel_credentials.c.channel_id == channel_id,
                    schema.channel_credentials.c.platform == "instagram",
                )
            ).first()
        if credential is None:
            problems.append(
                Problem(
                    "error", "instagram",
                    "channel has no connected Instagram credential",
                    "instagram.not_connected",
                )
            )
        elif credential.status != "connected":
            problems.append(
                Problem(
                    "error",
                    "instagram",
                    f"channel Instagram credential status is {credential.status}",
                    "instagram.not_connected",
                )
            )
        elif credential.verified_at is None:
            problems.append(
                Problem(
                    "error", "instagram",
                    "channel Instagram identity is not verified",
                    "instagram.not_verified",
                )
            )
        elif credential.expires_at is not None:
            expires_at = credential.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
            if expires_at <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7):
                problems.append(
                    Problem(
                        "warning", "instagram",
                        "channel Instagram token expires within 7 days",
                        "instagram.expiring",
                    )
                )


def check_channel(problems: list[Problem], channel_id: str) -> list[str]:
    """Validate the channel row and its resolved profile. Returns its platforms."""
    with tx() as conn:
        row = conn.execute(
            select(schema.channels).where(schema.channels.c.id == channel_id)
        ).first()

    if row is None:
        problems.append(Problem(
            "error", "channel",
            f"no channel {channel_id!r} in the database",
            "channel.missing",
        ))
        return []

    if row.status != "ready":
        problems.append(Problem(
            "warning", "channel",
            f"channel status is {row.status}, so claim() will not pick up its videos",
            "channel.not_ready",
        ))

    try:
        cfg = profiles.resolve_for_channel(channel_id)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        problems.append(Problem(
            "error", "niche", f"config will not load: {exc}", "profile.invalid"
        ))
        return []

    try:
        return validate_enabled_platforms(cfg, list(row.enabled_platforms or []))
    except PlatformConfigurationError as exc:
        problems.append(Problem("error", "platforms", str(exc), "platforms.invalid"))
        return []


def check_spend_switch(problems: list[Problem]) -> None:
    if not spend.is_live():
        problems.append(Problem(
            "warning", "spend",
            f"{spend.ENV_VAR} is not set, so no paid provider will be called. "
            "This is the safe default; set it when you mean to publish.",
            "spend.dry_run",
        ))


def run(channel_id: str) -> list[Problem]:
    problems: list[Problem] = []
    check_database(problems)
    platforms = check_channel(problems, channel_id)
    check_providers(problems)
    check_storage(problems)
    check_publishing(problems, channel_id, platforms)
    check_spend_switch(problems)
    return problems


def errors(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.severity == "error"]
