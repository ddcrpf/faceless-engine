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
    "ProfileError",
    "canonical_hash",
    "pick_form",
    "pin",
    "resolve",
    "resolve_for_channel",
]


def _project_of(conn, channel_id: str) -> str:
    row = conn.execute(
        select(schema.channels.c.project_id).where(schema.channels.c.id == channel_id)
    ).first()
    if not row or not row[0]:
        raise ProfileError(f"channel {channel_id!r} is not bound to a project")
    return str(row[0])


def _resolve(conn, *, project_id: str, override: dict[str, Any] | None) -> EffectiveConfig:
    from engine.profiles import store

    layers: list[tuple[str, dict[str, Any]]] = [
        ("workspace", store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF)),
        ("project", store.active_groups(conn, scope="project", scope_ref=project_id)),
        # The stream layer resolves empty until channels are bound to
        # project_streams rows in stage 3. It is present in the order so that
        # binding is a one-line change rather than a resolver rewrite.
        ("stream", {}),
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
            )
            .where(schema.videos.c.id == video_id)
        ).first()
        if not row:
            raise ProfileError(f"unknown video {video_id!r}")
        project_id = _project_of(conn, row.channel_id)
        if row.effective_config_id is not None:
            return _pinned(conn, project_id=project_id, config_id=int(row.effective_config_id))
        return _resolve(conn, project_id=project_id, override=row.profile_override)


def pin(conn, channel_id: str) -> int:
    """Resolve for a channel and intern the result; return effective_configs.id."""
    cfg = _resolve(conn, project_id=_project_of(conn, channel_id), override=None)
    return intern_effective(conn, cfg.raw)
