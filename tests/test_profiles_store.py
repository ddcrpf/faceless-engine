from __future__ import annotations

import pytest


def test_ensure_profile_is_idempotent(tmp_db):
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        first = store.ensure_profile(conn, scope="project", scope_ref="p1")
        second = store.ensure_profile(conn, scope="project", scope_ref="p1")
    assert first == second


def test_versions_number_from_one_and_increment(tmp_db):
    from sqlalchemy import select

    from engine import schema
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        v1 = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 1})
        v2 = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 2})
        numbers = conn.execute(
            select(schema.creative_profile_versions.c.version_no)
            .where(schema.creative_profile_versions.c.id.in_([v1, v2]))
            .order_by(schema.creative_profile_versions.c.version_no)
        ).scalars().all()
    assert numbers == [1, 2]


def test_creating_an_identical_version_returns_the_existing_one(tmp_db):
    # Versions are immutable and content-addressed. Saving a settings page
    # without changing anything must not manufacture a version.
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        first = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 1})
        again = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 1})
    assert first == again


def test_active_groups_is_empty_before_activation(tmp_db):
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 1})
        assert store.active_groups(conn, scope="project", scope_ref="p1") == {}


def test_active_groups_returns_the_activated_version(tmp_db):
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        profile_id = store.ensure_profile(conn, scope="project", scope_ref="p1")
        v1 = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 1})
        v2 = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 2})
        store.activate(conn, profile_id=profile_id, version_id=v2)
        assert store.active_groups(conn, scope="project", scope_ref="p1") == {"a": 2}
        store.activate(conn, profile_id=profile_id, version_id=v1)
        assert store.active_groups(conn, scope="project", scope_ref="p1") == {"a": 1}


def test_active_groups_is_empty_for_an_unknown_scope(tmp_db):
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        assert store.active_groups(conn, scope="stream", scope_ref="nope") == {}


def test_activating_a_version_from_another_profile_is_refused(tmp_db):
    from engine.db import tx
    from engine.profiles import store
    from engine.profiles.config import ProfileError

    with tx() as conn:
        other = store.ensure_profile(conn, scope="project", scope_ref="p2")
        v1 = store.create_version(conn, scope="project", scope_ref="p1", groups={"a": 1})
        with pytest.raises(ProfileError, match="does not belong"):
            store.activate(conn, profile_id=other, version_id=v1)


def test_interning_the_same_config_twice_returns_one_row(tmp_db):
    from engine.db import tx
    from engine.profiles import store

    cfg = {"forms": [{"key": "a"}], "review": {"gate3_required": True}}
    with tx() as conn:
        first = store.intern_effective(conn, cfg)
        again = store.intern_effective(conn, dict(reversed(list(cfg.items()))))
    assert first == again
