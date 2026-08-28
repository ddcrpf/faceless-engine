"""One-time import of a niche YAML into the workspace profile.

This is a migration, not a seeding path. New projects are created through the
product, never from a file -- a non-technical user has never heard of YAML.
Deleted together with engine/niche.py once both live channels are migrated.
"""

from __future__ import annotations

from sqlalchemy import select

from engine.profiles import store

# Project identity, not creative configuration. These live on the project row.
IDENTITY_KEYS = ("niche_key", "display_name")


def active_workspace_version(conn) -> int | None:
    """The workspace profile's active version id, or None if there isn't one."""
    from engine import schema

    row = conn.execute(
        select(schema.creative_profiles.c.active_version_id).where(
            schema.creative_profiles.c.scope == "workspace",
            schema.creative_profiles.c.scope_ref == schema.WORKSPACE_SCOPE_REF,
        )
    ).first()
    return int(row[0]) if row and row[0] is not None else None


def import_yaml_as_workspace(
    conn, niche_key: str, *, replace_active: bool = False
) -> int:
    """Write the YAML as the workspace profile's active version. Idempotent.

    Safe by default: an already-active workspace profile is left alone and its
    version id returned. Replacing it re-activates the single workspace profile
    under a different niche's forms, and items in flight on the first niche then
    resolve a config whose form keys they do not have -- so replacement is
    opt-in, and only the explicit operator migration command opts in.

    AGENTS.md invariant 4 depends on this default. Guarding at the call sites
    instead would make the invariant hold only while every caller remembers a
    keyword argument.
    """
    from engine import niche, schema

    if not replace_active:
        existing = active_workspace_version(conn)
        if existing is not None:
            return existing

    cfg = niche.load(niche_key)
    groups = {k: v for k, v in cfg.raw.items() if k not in IDENTITY_KEYS}

    profile_id = store.ensure_profile(
        conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
    )
    version_id = store.create_version(
        conn,
        scope="workspace",
        scope_ref=schema.WORKSPACE_SCOPE_REF,
        groups=groups,
        note=f"imported from niches/{niche_key}/niche.yaml",
    )
    store.activate(conn, profile_id=profile_id, version_id=version_id)
    return version_id
