"""Creative-profile endpoints.

The product contract is deliberately narrower than the storage model. A creator
addresses a version by its number, never by a row id, and no scope reference,
content hash, or profile identifier crosses this boundary -- those are storage
details, and `AGENTS.md` keeps implementation vocabulary out of creator
surfaces.

Authorization is resolved through `api.project_access` before any profile data
is read or written, so a non-member receives 404 rather than 403.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from api.deps import CurrentUserDep, require_current_user
from api.project_access import project_or_404
from engine import profiles as profiles_service
from engine import schema
from engine.db import tx
from engine.profiles import projection, store
from engine.profiles.config import ProfileError
from engine.profiles.merge import KEYED_LISTS

router = APIRouter(dependencies=[require_current_user])


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: dict[str, Any]
    note: str | None = Field(default=None, max_length=500)


class ProfilePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: dict[str, Any]


def _scope_ref(project_id: str, stream_key: str | None) -> tuple[str, str]:
    if stream_key:
        return "stream", profiles_service.stream_scope_ref(project_id, stream_key)
    return "project", project_id


def _flatten_keyed(entries: list[Any], path: str, key_field: str) -> dict[str, Any]:
    """Expand a keyed list into the same per-entry paths used by attribution."""
    out: dict[str, Any] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get(key_field) is None:
            return {path: entries}
        identity = entry[key_field]
        for field, value in entry.items():
            if field != key_field:
                out |= _flatten(value, f"{path}.{identity}.{field}.")
    return out


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """Dotted paths for the fields a layer actually sets.

    Keyed lists expand per entry so form overrides and comparisons agree with
    the merge layer's `forms.<key>.<field>` attribution paths.
    """
    path = prefix.rstrip(".")
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, inner in value.items():
            out |= _flatten(inner, f"{prefix}{key}.")
        return out
    if path in KEYED_LISTS and isinstance(value, list):
        return _flatten_keyed(value, path, KEYED_LISTS[path])
    return {path: value} if path else out


def _overridden(groups: dict[str, Any]) -> dict[str, bool]:
    """Which creator-visible fields this layer sets.

    Filtered through the same projection as `settings`: a stored version may
    contain internal paths -- the YAML importer writes them -- and listing them
    here would leak the field names the projection exists to hide.
    """
    return {
        path: True
        for path in _flatten(groups)
        if projection.is_creator_visible(path)
    }


def _config_response(cfg, *, scope: str, groups: dict[str, Any]) -> dict:
    return {
        "scope": scope,
        "settings": projection.project_settings(cfg.raw),
        "sources": projection.project_sources(cfg.sources),
        "overridden": _overridden(groups),
    }


#: `engine.profiles.validate` is written for whoever maintains a profile, not
#: for a creator: "resolved config must define >= 3 forms (anti-template
#: requirement)" names an internal rule and a schema key. Map what we know and
#: fall back to a generic sentence rather than forwarding the text.
_VALIDATION_MESSAGES = (
    ("must define >= 3 forms", "Keep at least three story structures enabled."),
    ("duplicate form keys", "Two story structures share the same name."),
    ("missing prompt", "This configuration is incomplete and cannot be used."),
    ("missing keys", "This configuration is incomplete and cannot be used."),
    ("factcheck_tools", "Fact-checking is not configured for this project."),
    ("missing voice", "Choose a narrator before saving."),
    ("placeholder", "Choose a narrator before saving."),
    ("at least one form", "Keep at least one story structure."),
    ("cannot be changed here", None),  # already product language
)


def _creator_message(exc: ProfileError) -> str:
    text = str(exc)
    for marker, sentence in _VALIDATION_MESSAGES:
        if marker in text:
            return sentence or text
    return "This change cannot be saved. Review the settings and try again."


def _reject_or_422(groups: dict[str, Any]) -> None:
    """Refuse a request that writes outside the creator contract.

    Request bodies only. `activate` and `duplicate` replay stored versions that
    legitimately contain internal paths -- the YAML importer writes them -- so
    they must not pass through here.
    """
    try:
        projection.reject_internal_paths(groups)
    except ProfileError as exc:
        raise HTTPException(422, str(exc)) from None


def _resolved_or_422(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ProfileError as exc:
        raise HTTPException(422, _creator_message(exc)) from None


def _version_row_or_404(conn, *, scope: str, scope_ref: str, version: int):
    p, v = schema.creative_profiles, schema.creative_profile_versions
    row = conn.execute(
        select(v.c.id, v.c.groups)
        .select_from(v.join(p, v.c.profile_id == p.c.id))
        .where(p.c.scope == scope, p.c.scope_ref == scope_ref, v.c.version_no == version)
    ).first()
    if row is None:
        raise HTTPException(404, "version not found")
    return row


def _iso(value):
    return value.isoformat() if isinstance(value, dt.datetime) else value


# --------------------------------------------------------------------------
# Project and stream scope
# --------------------------------------------------------------------------


@router.get("/projects/{project_id}/profile")
def read_profile(user: CurrentUserDep, project_id: str, stream: str | None = None):
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, scope_ref = _scope_ref(project_id, stream)
        cfg = _resolved_or_422(
            profiles_service.resolve_for_project, conn, project_id, stream_key=stream
        )
        groups = store.active_groups(conn, scope=scope, scope_ref=scope_ref)
    return _config_response(cfg, scope=scope, groups=groups)


@router.put("/projects/{project_id}/profile")
def update_profile(
    user: CurrentUserDep, project_id: str, request: ProfileUpdate, stream: str | None = None
):
    """Append a version and activate it. Editing never mutates a stored version."""
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, scope_ref = _scope_ref(project_id, stream)
        _reject_or_422(request.groups)
        # Validate the resulting configuration before persisting anything.
        _resolved_or_422(
            profiles_service.preview, conn, project_id,
            groups=request.groups, stream_key=stream,
        )
        profile_id = store.ensure_profile(conn, scope=scope, scope_ref=scope_ref)
        version_id = store.create_version(
            conn, scope=scope, scope_ref=scope_ref, groups=request.groups,
            note=request.note, created_by=user.id,
        )
        store.activate(conn, profile_id=profile_id, version_id=version_id)
        cfg = profiles_service.resolve_for_project(conn, project_id, stream_key=stream)
        groups = store.active_groups(conn, scope=scope, scope_ref=scope_ref)
    return _config_response(cfg, scope=scope, groups=groups)


@router.post("/projects/{project_id}/profile/preview")
def preview_profile(
    user: CurrentUserDep, project_id: str, request: ProfilePreview, stream: str | None = None
):
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, _ = _scope_ref(project_id, stream)
        _reject_or_422(request.groups)
        cfg = _resolved_or_422(
            profiles_service.preview, conn, project_id,
            groups=request.groups, stream_key=stream,
        )
    return _config_response(cfg, scope=scope, groups=request.groups)


@router.get("/projects/{project_id}/profile/versions")
def list_profile_versions(user: CurrentUserDep, project_id: str, stream: str | None = None):
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, scope_ref = _scope_ref(project_id, stream)
        versions = profiles_service.list_versions(conn, scope=scope, scope_ref=scope_ref)
    return {
        "scope": scope,
        "versions": [{**v, "created_at": _iso(v["created_at"])} for v in versions],
    }


@router.post("/projects/{project_id}/profile/versions/{version}/activate")
def activate_profile_version(
    user: CurrentUserDep, project_id: str, version: int, stream: str | None = None
):
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, scope_ref = _scope_ref(project_id, stream)
        row = _version_row_or_404(conn, scope=scope, scope_ref=scope_ref, version=version)
        # Restoring an old version must still produce a valid configuration:
        # the layers around it may have changed since it was written.
        _resolved_or_422(
            profiles_service.preview, conn, project_id,
            groups=dict(row.groups), stream_key=stream,
        )
        profile_id = store.ensure_profile(conn, scope=scope, scope_ref=scope_ref)
        store.activate(conn, profile_id=profile_id, version_id=int(row.id))
        cfg = profiles_service.resolve_for_project(conn, project_id, stream_key=stream)
        groups = store.active_groups(conn, scope=scope, scope_ref=scope_ref)
    return _config_response(cfg, scope=scope, groups=groups)


@router.post("/projects/{project_id}/profile/versions/{version}/duplicate")
def duplicate_profile_version(
    user: CurrentUserDep, project_id: str, version: int, stream: str | None = None
):
    """Copy an old version to the top of the history without activating it."""
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, scope_ref = _scope_ref(project_id, stream)
        row = _version_row_or_404(conn, scope=scope, scope_ref=scope_ref, version=version)
        store.create_version(
            conn, scope=scope, scope_ref=scope_ref, groups=dict(row.groups),
            note=f"duplicated from version {version}", created_by=user.id,
        )
        versions = profiles_service.list_versions(conn, scope=scope, scope_ref=scope_ref)
    return {
        "scope": scope,
        "versions": [{**v, "created_at": _iso(v["created_at"])} for v in versions],
    }


@router.get("/projects/{project_id}/profile/compare")
def compare_profile_versions(
    user: CurrentUserDep, project_id: str, a: int, b: int, stream: str | None = None
):
    with tx() as conn:
        project_or_404(conn, user_id=user.id, project_id=project_id)
        scope, scope_ref = _scope_ref(project_id, stream)
        left = _version_row_or_404(conn, scope=scope, scope_ref=scope_ref, version=a)
        right = _version_row_or_404(conn, scope=scope, scope_ref=scope_ref, version=b)

    before, after = _flatten(dict(left.groups)), _flatten(dict(right.groups))
    # Stored versions may hold internal paths the importer wrote. A diff that
    # listed them would name the fields the projection exists to hide, and
    # report changes to settings a creator cannot see or act on.
    changed = [
        {"field": field, "from": before.get(field), "to": after.get(field)}
        for field in sorted(set(before) | set(after))
        if projection.is_creator_visible(field) and before.get(field) != after.get(field)
    ]
    return {"scope": scope, "a": a, "b": b, "changed": changed}


# --------------------------------------------------------------------------
# Video scope
# --------------------------------------------------------------------------
#
# An override re-resolves and re-pins immediately. The pin is what workers read,
# so writing the override without re-pinning would leave the item running on the
# configuration it had before the creator changed it.


def _video_config(conn, video_row) -> dict:
    cfg = _resolved_or_422(profiles_service.resolve, video_row.id)
    return {
        "scope": "video",
        "settings": projection.project_settings(cfg.raw),
        "sources": projection.project_sources(cfg.sources),
        "overridden": _overridden(dict(video_row.profile_override or {})),
    }


def _repin(conn, video_row, override: dict[str, Any] | None) -> dict:
    cfg = _resolved_or_422(
        profiles_service.apply_override, conn, video_row.id, override
    )
    return {
        "scope": "video",
        "settings": projection.project_settings(cfg.raw),
        "sources": projection.project_sources(cfg.sources),
        "overridden": _overridden(override or {}),
    }


@router.get("/videos/{video_id}/profile")
def read_video_profile(user: CurrentUserDep, video_id: str):
    from api.project_access import video_project_or_404

    with tx() as conn:
        row = video_project_or_404(conn, user_id=user.id, video_id=video_id)
        return _video_config(conn, row)


@router.put("/videos/{video_id}/override")
def apply_video_override(user: CurrentUserDep, video_id: str, request: ProfileUpdate):
    from api.project_access import video_project_or_404

    with tx() as conn:
        row = video_project_or_404(conn, user_id=user.id, video_id=video_id)
        _reject_or_422(request.groups)
        return _repin(conn, row, request.groups)


@router.delete("/videos/{video_id}/override")
def clear_video_override(user: CurrentUserDep, video_id: str):
    from api.project_access import video_project_or_404

    with tx() as conn:
        row = video_project_or_404(conn, user_id=user.id, video_id=video_id)
        return _repin(conn, row, None)
