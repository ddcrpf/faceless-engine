"""Persistence for creative profiles.

Every function takes a live connection so the caller owns the transaction,
matching engine/projects.py and engine/audit.py.

Versions are immutable. There is no update path by design: editing a profile
means appending a version and activating it, which is what makes the history
in the UI trustworthy.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select

from engine import schema
from engine.profiles.config import ProfileError, canonical_hash


def ensure_profile(conn, *, scope: str, scope_ref: str) -> str:
    t = schema.creative_profiles
    row = conn.execute(
        select(t.c.id).where(t.c.scope == scope, t.c.scope_ref == scope_ref)
    ).first()
    if row:
        return str(row[0])
    profile_id = f"cp_{uuid.uuid4().hex[:10]}"
    conn.execute(t.insert().values(id=profile_id, scope=scope, scope_ref=scope_ref))
    return profile_id


def create_version(
    conn,
    *,
    scope: str,
    scope_ref: str,
    groups: dict[str, Any],
    note: str | None = None,
    created_by: str | None = None,
) -> int:
    """Append a version. Idempotent: identical content returns the existing id."""
    profile_id = ensure_profile(conn, scope=scope, scope_ref=scope_ref)
    digest = canonical_hash(groups)
    t = schema.creative_profile_versions

    existing = conn.execute(
        select(t.c.id).where(t.c.profile_id == profile_id, t.c.content_hash == digest)
    ).first()
    if existing:
        return int(existing[0])

    highest = conn.execute(
        select(func.max(t.c.version_no)).where(t.c.profile_id == profile_id)
    ).scalar()
    res = conn.execute(
        t.insert().values(
            profile_id=profile_id,
            version_no=int(highest or 0) + 1,
            groups=groups,
            content_hash=digest,
            note=note,
            created_by=created_by,
        )
    )
    return int(res.inserted_primary_key[0])


def activate(conn, *, profile_id: str, version_id: int) -> None:
    t = schema.creative_profile_versions
    owner = conn.execute(select(t.c.profile_id).where(t.c.id == version_id)).first()
    if not owner:
        raise ProfileError(f"unknown profile version {version_id}")
    if str(owner[0]) != profile_id:
        raise ProfileError(
            f"version {version_id} does not belong to profile {profile_id!r}"
        )
    conn.execute(
        schema.creative_profiles.update()
        .where(schema.creative_profiles.c.id == profile_id)
        .values(active_version_id=version_id)
    )


def active_groups(conn, *, scope: str, scope_ref: str) -> dict[str, Any]:
    """The active version's groups, or {} when there is no profile or none active."""
    p = schema.creative_profiles
    v = schema.creative_profile_versions
    row = conn.execute(
        select(v.c.groups)
        .select_from(p.join(v, p.c.active_version_id == v.c.id))
        .where(p.c.scope == scope, p.c.scope_ref == scope_ref)
    ).first()
    return dict(row[0]) if row else {}


def intern_effective(conn, cfg: dict[str, Any]) -> int:
    """Record a resolved config; return its id. Idempotent on content."""
    digest = canonical_hash(cfg)
    t = schema.effective_configs
    row = conn.execute(select(t.c.id).where(t.c.content_hash == digest)).first()
    if row:
        return int(row[0])
    res = conn.execute(t.insert().values(content_hash=digest, config=cfg))
    return int(res.inserted_primary_key[0])
