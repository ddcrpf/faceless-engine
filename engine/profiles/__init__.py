"""Versioned creative profiles.

Replaces engine/niche.py. Configuration is resolved through
workspace -> project -> stream -> item and pinned to the item that ran on it,
so a video published in June still explains itself after five profile edits.

Resolution happens once, when the item is created. If a prompt were re-read on
every tick, editing it while a video sat in SCRIPTING would change the rules
between the script pass and the revision pass, and the item's recorded
provenance would be false.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from engine import schema
from engine.db import tx
from engine.profiles.config import EffectiveConfig, ProfileError, canonical_hash
from engine.profiles.merge import merge_layers
from engine.profiles.selection import pick_form
from engine.profiles.store import intern_effective
from engine.profiles.validate import validate_effective

__all__ = [
    "EffectiveConfig",
    "apply_override",
    "ProfileError",
    "canonical_hash",
    "list_versions",
    "pick_form",
    "pin",
    "preview",
    "resolve",
    "resolve_for_channel",
    "resolve_for_project",
    "stream_scope_ref",
]


def _project_of(conn, channel_id: str) -> str:
    row = conn.execute(
        select(schema.channels.c.project_id).where(schema.channels.c.id == channel_id)
    ).first()
    if not row or not row[0]:
        raise ProfileError(f"channel {channel_id!r} is not bound to a project")
    return str(row[0])


def stream_scope_ref(project_id: str, stream_key: str) -> str:
    """A stream profile is scoped to one stream of one project."""
    return f"{project_id}:{stream_key}"


def _resolve(
    conn,
    *,
    project_id: str,
    override: dict[str, Any] | None,
    stream_key: str | None = None,
    project_groups: dict[str, Any] | None = None,
) -> EffectiveConfig:
    """Flatten the layer stack.

    `project_groups` substitutes a proposed project layer for the stored one so a
    change can be previewed without being saved.
    """
    from engine.profiles import store

    if project_groups is None:
        project_groups = store.active_groups(conn, scope="project", scope_ref=project_id)
    stream_groups: dict[str, Any] = {}
    if stream_key:
        stream_groups = store.active_groups(
            conn, scope="stream", scope_ref=stream_scope_ref(project_id, stream_key)
        )

    layers: list[tuple[str, dict[str, Any]]] = [
        ("workspace", store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF)),
        ("project", project_groups),
        ("stream", stream_groups),
        ("item", override or {}),
    ]
    merged, sources = merge_layers(layers)
    validate_effective(merged)
    return EffectiveConfig(
        project_id=project_id,
        raw=merged,
        content_hash=canonical_hash(merged),
        sources=sources,
    )


def resolve_for_project(
    conn, project_id: str, *, stream_key: str | None = None
) -> EffectiveConfig:
    """Effective configuration at project or stream scope.

    The settings surfaces need this: they describe what future items will use,
    which is not the same as what any existing item was pinned to.
    """
    return _resolve(conn, project_id=project_id, override=None, stream_key=stream_key)


def resolve_for_draft(
    conn,
    project_id: str,
    *,
    stream_key: str | None = None,
    override: dict[str, Any] | None = None,
) -> EffectiveConfig:
    """Effective configuration for a draft, item override included.

    The same layer stack a production start will pin: workspace, project,
    stream, then the draft's own override. Estimating from project and stream
    scope alone silently drops the creator's per-video choices, which are
    exactly the ones that move the cost.
    """
    return _resolve(
        conn, project_id=project_id, override=override, stream_key=stream_key
    )


def preview(
    conn,
    project_id: str,
    *,
    groups: dict[str, Any],
    stream_key: str | None = None,
) -> EffectiveConfig:
    """Resolve a proposed project layer without persisting it.

    Validation runs, so an edit that breaks a floor is refused before the user
    saves rather than after.
    """
    return _resolve(
        conn,
        project_id=project_id,
        override=None,
        stream_key=stream_key,
        project_groups=groups,
    )


def list_versions(conn, *, scope: str, scope_ref: str) -> list[dict[str, Any]]:
    """Version history for one scope, newest first.

    Deliberately projects a product shape: a creator-facing version number, the
    note, the author and the active flag. Internal row identifiers stay out of
    the contract -- callers address a version by its number.
    """
    p = schema.creative_profiles
    v = schema.creative_profile_versions
    profile = conn.execute(
        select(p.c.id, p.c.active_version_id).where(
            p.c.scope == scope, p.c.scope_ref == scope_ref
        )
    ).first()
    if not profile:
        return []
    rows = conn.execute(
        select(v.c.id, v.c.version_no, v.c.note, v.c.created_by, v.c.created_at)
        .where(v.c.profile_id == profile.id)
        .order_by(v.c.version_no.desc())
    ).all()
    return [
        {
            "version": int(r.version_no),
            "note": r.note,
            "created_by": r.created_by,
            "created_at": r.created_at,
            "active": r.id == profile.active_version_id,
        }
        for r in rows
    ]


def resolve_for_channel(channel_id: str) -> EffectiveConfig:
    """Config for work not yet attached to an item, such as topic proposal."""
    with tx() as conn:
        return _resolve(conn, project_id=_project_of(conn, channel_id), override=None)


def _pinned(conn, *, project_id: str, config_id: int) -> EffectiveConfig:
    row = conn.execute(
        select(schema.effective_configs.c.config, schema.effective_configs.c.content_hash)
        .where(schema.effective_configs.c.id == config_id)
    ).first()
    if not row:
        raise ProfileError(f"pinned config {config_id} is missing")
    return EffectiveConfig(
        project_id=project_id,
        raw=dict(row[0]),
        content_hash=str(row[1]),
        # Empty by design on a pinned read. Attribution describes the layer
        # hierarchy as it stands now, which is a settings-UI concern; the pin is
        # a flattened snapshot and the versions that produced it may since have
        # been superseded. Live resolution is what carries `sources`.
        sources={},
    )


def resolve(video_id: str) -> EffectiveConfig:
    """The only lookup a worker is allowed to do.

    Returns the PINNED config whenever `videos.effective_config_id` is set. Live
    layer resolution runs only when the pin is absent, because re-reading the
    layers on every tick would let an edit landing mid-pipeline change the rules
    between the script pass and the revision pass while the item's recorded
    provenance still named the old config.

    `sources` is empty for a pinned read -- see `_pinned`.
    """
    with tx() as conn:
        row = conn.execute(
            select(
                schema.videos.c.channel_id,
                schema.videos.c.profile_override,
                schema.videos.c.effective_config_id,
                schema.videos.c.stream_key,
            )
            .where(schema.videos.c.id == video_id)
        ).first()
        if not row:
            raise ProfileError(f"unknown video {video_id!r}")
        project_id = _project_of(conn, row.channel_id)
        if row.effective_config_id is not None:
            return _pinned(conn, project_id=project_id, config_id=int(row.effective_config_id))
        return _resolve(
            conn,
            project_id=project_id,
            stream_key=row.stream_key,
            override=row.profile_override,
        )


def apply_override(
    conn, video_id: str, override: dict[str, Any] | None
) -> EffectiveConfig:
    """Set (or clear) an item override, then re-resolve and re-pin.

    The pin is what workers read. Writing the override without re-pinning would
    leave the item running the configuration it had before the creator changed
    it, which is the failure this subsystem exists to prevent.
    """
    row = conn.execute(
        select(
            schema.videos.c.id,
            schema.videos.c.channel_id,
            schema.videos.c.stream_key,
        ).where(
            schema.videos.c.id == video_id
        )
    ).first()
    if not row:
        raise ProfileError(f"unknown video {video_id!r}")

    project_id = _project_of(conn, row.channel_id)
    cfg = _resolve(
        conn,
        project_id=project_id,
        stream_key=row.stream_key,
        override=override,
    )
    config_id = intern_effective(conn, cfg.raw)
    conn.execute(
        schema.videos.update()
        .where(schema.videos.c.id == video_id)
        .values(profile_override=override, effective_config_id=config_id)
    )
    return cfg


def pin(conn, channel_id: str) -> int:
    """Resolve for a channel and intern the result; return effective_configs.id."""
    cfg = _resolve(conn, project_id=_project_of(conn, channel_id), override=None)
    return intern_effective(conn, cfg.raw)
