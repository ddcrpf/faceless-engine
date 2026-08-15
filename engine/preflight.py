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

import os
from dataclasses import dataclass

from sqlalchemy import select

from engine import niche as niche_mod
from engine import schema, spend
from engine.db import tx, url


@dataclass(frozen=True)
class Problem:
    severity: str  # "error" blocks a live run; "warning" is worth knowing
    where: str
    message: str

    def __str__(self) -> str:
        mark = "ERROR" if self.severity == "error" else "warn "
        return f"[{mark}] {self.where}: {self.message}"


def _env(problems: list[Problem], name: str, *, where: str, hint: str = "") -> str | None:
    value = os.environ.get(name)
    if not value:
        problems.append(Problem("error", where, f"{name} is not set{hint and ' -- ' + hint}"))
        return None
    return value


def check_database(problems: list[Problem]) -> None:
    if not os.environ.get("DATABASE_URL"):
        problems.append(Problem(
            "error", "database",
            "DATABASE_URL is not set, so this process is using the local SQLite "
            f"fallback ({url()}). In a container that is an empty database that "
            "looks healthy and reports zeros.",
        ))
    try:
        from engine import db

        db.assert_schema_ready()
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        problems.append(Problem("error", "database", str(exc)))


def check_storage(problems: list[Problem]) -> None:
    for var in ("STORAGE_ENDPOINT_URL", "STORAGE_ACCESS_KEY", "STORAGE_SECRET_KEY"):
        _env(problems, var, where="storage")

    public = os.environ.get("STORAGE_PUBLIC_URL") or os.environ.get("STORAGE_ENDPOINT_URL")
    if public and _looks_internal(public):
        problems.append(Problem(
            "error", "storage",
            f"STORAGE_PUBLIC_URL resolves to an internal address ({public}). "
            "Instagram fetches the render from this URL over the public "
            "internet; it will fail ~200s into publishing with an opaque error.",
        ))


def _looks_internal(u: str) -> bool:
    lowered = u.lower()
    return any(
        marker in lowered
        for marker in ("localhost", "127.0.0.1", "://minio", "://storage:", ".internal", "0.0.0.0")
    )


def check_providers(problems: list[Problem]) -> None:
    _env(problems, "ANTHROPIC_API_KEY", where="anthropic")
    _env(problems, "ELEVENLABS_API_KEY", where="elevenlabs")
    _env(problems, "REPLICATE_API_KEY", where="replicate",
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
                Problem("error", "youtube", "channel has no connected YouTube credential")
            )
        elif credential.status != "connected":
            problems.append(
                Problem(
                    "error",
                    "youtube",
                    f"channel YouTube credential status is {credential.status}",
                )
            )
        elif credential.verified_at is None:
            problems.append(
                Problem("error", "youtube", "channel YouTube identity is not verified")
            )
    if "instagram" in platforms:
        _env(problems, "IG_ACCESS_TOKEN", where="instagram")


def check_channel(problems: list[Problem], channel_id: str) -> list[str]:
    """Validate the channel row and its niche config. Returns its platforms."""
    with tx() as conn:
        row = conn.execute(
            select(schema.channels).where(schema.channels.c.id == channel_id)
        ).first()

    if row is None:
        problems.append(Problem("error", "channel", f"no channel {channel_id!r} in the database"))
        return []

    if row.status != "ready":
        problems.append(Problem(
            "warning", "channel",
            f"channel status is {row.status}, so claim() will not pick up its videos",
        ))

    try:
        cfg = niche_mod.for_channel(channel_id)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        problems.append(Problem("error", "niche", f"config will not load: {exc}"))
        return []

    platforms = list(cfg.get("publish", {}).get("platforms", []))
    if not platforms:
        problems.append(Problem(
            "warning", "niche", "publish.platforms is empty; nothing will be posted"
        ))

    if "instagram" in platforms:
        accounts = row.platform_accounts or {}
        ig = accounts.get("instagram")
        if isinstance(ig, dict):
            if not ig.get("ig_user_id"):
                problems.append(Problem(
                    "error", "instagram",
                    "channels.platform_accounts['instagram']['ig_user_id'] is not set",
                ))
        elif ig:
            # platform_accounts is free-form JSON with no enforced shape, so it
            # can hold a bare string. publishing.py chains .get().get() on it and
            # would raise AttributeError mid-publish -- after the YouTube upload.
            problems.append(Problem(
                "error", "instagram",
                f"channels.platform_accounts['instagram'] is {type(ig).__name__} "
                f"({ig!r}), expected an object like {{'ig_user_id': '...'}}",
            ))
        else:
            problems.append(Problem(
                "error", "instagram",
                "channels.platform_accounts has no 'instagram' entry",
            ))

    return platforms


def check_spend_switch(problems: list[Problem]) -> None:
    if not spend.is_live():
        problems.append(Problem(
            "warning", "spend",
            f"{spend.ENV_VAR} is not set, so no paid provider will be called. "
            "This is the safe default; set it when you mean to publish.",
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
