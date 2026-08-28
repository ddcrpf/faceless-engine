from __future__ import annotations

import json
import pathlib

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "history_animation_golden.json"


def test_import_activates_a_workspace_version_matching_the_yaml(tmp_db):
    from engine import schema
    from engine.db import tx
    from engine.profiles import store
    from engine.profiles.importer import import_yaml_as_workspace

    with tx() as conn:
        import_yaml_as_workspace(conn, "history-animation")
        groups = store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
        )

    assert groups == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_import_strips_identity_keys(tmp_db):
    from engine import schema
    from engine.db import tx
    from engine.profiles import store
    from engine.profiles.importer import import_yaml_as_workspace

    with tx() as conn:
        import_yaml_as_workspace(conn, "history-animation")
        groups = store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
        )

    assert "niche_key" not in groups
    assert "display_name" not in groups


def test_importing_twice_does_not_create_a_second_version(tmp_db):
    from sqlalchemy import func, select

    from engine import schema
    from engine.db import tx
    from engine.profiles.importer import import_yaml_as_workspace

    with tx() as conn:
        import_yaml_as_workspace(conn, "history-animation")
        import_yaml_as_workspace(conn, "history-animation")
        count = conn.execute(
            select(func.count()).select_from(schema.creative_profile_versions)
        ).scalar()

    assert count == 1


def test_importing_a_second_niche_leaves_the_active_profile_alone_by_default(tmp_db):
    """AGENTS.md invariant 4, enforced by the function rather than by its callers.

    Replacing the workspace profile means items in flight on the first niche
    resolve a config whose form keys they do not have.
    """
    from engine import schema
    from engine.db import tx
    from engine.profiles import store
    from engine.profiles.importer import import_yaml_as_workspace

    with tx() as conn:
        import_yaml_as_workspace(conn, "history-animation")
        before = store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
        )["forms"]
        import_yaml_as_workspace(conn, "science-discovery")
        after = store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
        )["forms"]

    assert [f["key"] for f in after] == [f["key"] for f in before]


def test_an_operator_can_still_replace_the_profile_explicitly(tmp_db):
    from engine import schema
    from engine.db import tx
    from engine.profiles import store
    from engine.profiles.importer import import_yaml_as_workspace

    with tx() as conn:
        import_yaml_as_workspace(conn, "history-animation")
        import_yaml_as_workspace(conn, "science-discovery", replace_active=True)
        after = store.active_groups(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
        )["forms"]

    assert "mechanism" in [f["key"] for f in after]
