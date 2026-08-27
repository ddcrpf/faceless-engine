"""One-time import of a niche YAML into the workspace profile.

This is a migration, not a seeding path. New projects are created through the
product, never from a file -- a non-technical user has never heard of YAML.
Deleted together with engine/niche.py once both live channels are migrated.
"""

from __future__ import annotations

from engine.profiles import store

# Project identity, not creative configuration. These live on the project row.
IDENTITY_KEYS = ("niche_key", "display_name")


def import_yaml_as_workspace(conn, niche_key: str) -> int:
    """Write the YAML as the workspace profile's active version. Idempotent."""
    from engine import niche, schema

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
