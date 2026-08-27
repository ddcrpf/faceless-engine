from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError


def test_tables_exist(tmp_db):
    from sqlalchemy import inspect

    from engine import db

    names = set(inspect(db.engine()).get_table_names())
    assert {"creative_profiles", "creative_profile_versions", "effective_configs"} <= names


def test_videos_gains_the_profile_columns(tmp_db):
    from engine import schema

    assert "profile_override" in schema.videos.c
    assert "effective_config_id" in schema.videos.c


def test_only_one_workspace_profile_can_exist(tmp_db):
    # The empty-string scope_ref is what makes this constraint bite. With NULL,
    # SQL treats every workspace row as distinct and the guard does nothing.
    from engine import schema
    from engine.db import tx

    with tx() as conn:
        conn.execute(schema.creative_profiles.insert().values(
            id="cp_ws", scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
        ))
    with pytest.raises(IntegrityError):
        with tx() as conn:
            conn.execute(schema.creative_profiles.insert().values(
                id="cp_ws2", scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
            ))


def test_effective_config_hash_is_unique(tmp_db):
    from engine import schema
    from engine.db import tx

    with tx() as conn:
        conn.execute(schema.effective_configs.insert().values(
            content_hash="abc123", config={"forms": []},
        ))
    with pytest.raises(IntegrityError):
        with tx() as conn:
            conn.execute(schema.effective_configs.insert().values(
                content_hash="abc123", config={"forms": []},
            ))


def test_a_version_number_cannot_repeat_within_a_profile(tmp_db):
    from engine import schema
    from engine.db import tx

    with tx() as conn:
        conn.execute(schema.creative_profiles.insert().values(
            id="cp_p1", scope="project", scope_ref="proj-1",
        ))
        conn.execute(schema.creative_profile_versions.insert().values(
            profile_id="cp_p1", version_no=1, groups={"a": 1}, content_hash="h1",
        ))
    with pytest.raises(IntegrityError):
        with tx() as conn:
            conn.execute(schema.creative_profile_versions.insert().values(
                profile_id="cp_p1", version_no=1, groups={"a": 2}, content_hash="h2",
            ))


def test_videos_no_longer_carries_the_niche_config_pin(tmp_db):
    from engine import schema

    assert "niche_config_version_id" not in schema.videos.c
    assert "effective_config_id" in schema.videos.c


def test_niche_config_versions_table_is_gone(tmp_db):
    from sqlalchemy import inspect

    from engine import db

    assert "niche_config_versions" not in set(inspect(db.engine()).get_table_names())
