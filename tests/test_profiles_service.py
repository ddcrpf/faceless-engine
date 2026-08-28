"""Engine-side operations the product API needs.

These sit below the HTTP layer: resolution at project and stream scope, version
listing, and preview of an unsaved change.
"""

from __future__ import annotations

import copy
import json
import pathlib

import pytest

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "history_animation_golden.json"


def _groups() -> dict:
    return copy.deepcopy(json.loads(GOLDEN.read_text(encoding="utf-8")))


def _seed(conn, *, project_id="p1"):
    from engine import schema
    from engine.profiles import store

    conn.execute(schema.projects.insert().values(
        id=project_id, display_name=project_id, platform="youtube",
        timezone="UTC", status="active",
    ))
    pid = store.ensure_profile(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF)
    v = store.create_version(
        conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF, groups=_groups()
    )
    store.activate(conn, profile_id=pid, version_id=v)


def test_resolve_for_project_needs_no_channel(tmp_db):
    from engine import profiles
    from engine.db import tx

    with tx() as conn:
        _seed(conn)
        cfg = profiles.resolve_for_project(conn, "p1")

    assert cfg.project_id == "p1"
    assert cfg["prompts"]["target_words"] == 130
    assert cfg.sources["prompts.target_words"] == "workspace"


def test_resolve_for_project_applies_the_project_layer(tmp_db):
    from engine import profiles
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        _seed(conn)
        pid = store.ensure_profile(conn, scope="project", scope_ref="p1")
        v = store.create_version(
            conn, scope="project", scope_ref="p1",
            groups={"prompts": {"target_words": 88}},
        )
        store.activate(conn, profile_id=pid, version_id=v)
        cfg = profiles.resolve_for_project(conn, "p1")

    assert cfg["prompts"]["target_words"] == 88
    assert cfg.sources["prompts.target_words"] == "project"


def test_resolve_for_stream_layers_above_the_project(tmp_db):
    from engine import profiles
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        _seed(conn)
        pid = store.ensure_profile(conn, scope="project", scope_ref="p1")
        v = store.create_version(conn, scope="project", scope_ref="p1",
                                 groups={"prompts": {"target_words": 88}})
        store.activate(conn, profile_id=pid, version_id=v)
        sid = store.ensure_profile(conn, scope="stream", scope_ref="p1:youtube_short")
        sv = store.create_version(conn, scope="stream", scope_ref="p1:youtube_short",
                                  groups={"prompts": {"target_words": 55}})
        store.activate(conn, profile_id=sid, version_id=sv)
        cfg = profiles.resolve_for_project(conn, "p1", stream_key="youtube_short")

    assert cfg["prompts"]["target_words"] == 55
    assert cfg.sources["prompts.target_words"] == "stream"


def test_preview_resolves_without_persisting_anything(tmp_db):
    from sqlalchemy import func, select

    from engine import profiles, schema
    from engine.db import tx

    with tx() as conn:
        _seed(conn)
        before = conn.execute(
            select(func.count()).select_from(schema.creative_profile_versions)
        ).scalar()
        cfg = profiles.preview(conn, "p1", groups={"prompts": {"target_words": 42}})
        after = conn.execute(
            select(func.count()).select_from(schema.creative_profile_versions)
        ).scalar()

    assert cfg["prompts"]["target_words"] == 42
    assert cfg.sources["prompts.target_words"] == "project"
    assert before == after


def test_preview_rejects_a_change_that_breaks_the_form_floor(tmp_db):
    from engine import profiles
    from engine.db import tx
    from engine.profiles.config import ProfileError

    base = _groups()
    disable_all_but_two = [{"key": f["key"], "enabled": False} for f in base["forms"][2:]]

    with tx() as conn:
        _seed(conn)
        with pytest.raises(ProfileError, match=">= 3 forms"):
            profiles.preview(conn, "p1", groups={"forms": disable_all_but_two})


def test_list_versions_reports_number_note_and_active_flag(tmp_db):
    from engine import profiles
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        _seed(conn)
        pid = store.ensure_profile(conn, scope="project", scope_ref="p1")
        v1 = store.create_version(conn, scope="project", scope_ref="p1",
                                  groups={"prompts": {"target_words": 1}}, note="first")
        v2 = store.create_version(conn, scope="project", scope_ref="p1",
                                  groups={"prompts": {"target_words": 2}}, note="second")
        store.activate(conn, profile_id=pid, version_id=v2)
        listed = profiles.list_versions(conn, scope="project", scope_ref="p1")

    assert [v["version"] for v in listed] == [2, 1]          # newest first
    assert [v["active"] for v in listed] == [True, False]
    assert [v["note"] for v in listed] == ["second", "first"]
    assert all("profile_id" not in v and "id" not in v for v in listed), (
        "internal identifiers must not reach the product contract"
    )
    assert v1 != v2
