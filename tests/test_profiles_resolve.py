from __future__ import annotations

import pytest


def _cfg(**over):
    from engine.profiles.config import EffectiveConfig, canonical_hash

    raw = {
        "forms": [
            {"key": "a", "description": "A", "weight": 1.0},
            {"key": "b", "description": "B", "weight": 1.0},
            {"key": "c", "description": "C", "weight": 1.0, "enabled": False},
        ],
        "render": {"renderer": "ken_burns"},
        "review": {"gate3_required": True},
    }
    raw.update(over)
    return EffectiveConfig(
        project_id="p1", raw=raw, content_hash=canonical_hash(raw), sources={}
    )


def test_forms_excludes_disabled_entries():
    assert [f["key"] for f in _cfg().forms] == ["a", "b"]


def test_form_lookup_finds_a_disabled_form_by_key():
    # Disabled means "not offered for rotation", not "erased". A video already
    # pinned to a form must still resolve its description.
    assert _cfg().form("c")["description"] == "C"


def test_form_lookup_raises_on_unknown_key():
    from engine.profiles.config import ProfileError

    with pytest.raises(ProfileError, match="unknown form_key"):
        _cfg().form("nope")


def test_renderer_and_gate3_read_through():
    cfg = _cfg()
    assert cfg.renderer() == "ken_burns"
    assert cfg.gate3_required is True


def test_getitem_and_get():
    cfg = _cfg()
    assert cfg["render"]["renderer"] == "ken_burns"
    assert cfg.get("missing", "fallback") == "fallback"


def test_canonical_hash_is_stable_across_key_order():
    from engine.profiles.config import canonical_hash

    assert canonical_hash({"a": 1, "b": 2}) == canonical_hash({"b": 2, "a": 1})


def _seed_project(conn, *, project_id="proj-1", channel_id="ch-1"):
    from engine import schema

    conn.execute(schema.projects.insert().values(
        id=project_id, display_name=project_id, platform="youtube",
        timezone="UTC", status="active",
    ))
    conn.execute(schema.channels.insert().values(
        id=channel_id, display_name=channel_id, niche_key="history-animation",
        project_id=project_id, platform_accounts={}, status="ready",
    ))


def _base_groups():
    import copy
    import json
    import pathlib

    golden = pathlib.Path(__file__).parent / "fixtures" / "history_animation_golden.json"
    return copy.deepcopy(json.loads(golden.read_text(encoding="utf-8")))


def _activate(conn, *, scope, scope_ref, groups):
    from engine.profiles import store

    profile_id = store.ensure_profile(conn, scope=scope, scope_ref=scope_ref)
    version_id = store.create_version(conn, scope=scope, scope_ref=scope_ref, groups=groups)
    store.activate(conn, profile_id=profile_id, version_id=version_id)


def test_resolve_for_channel_returns_the_workspace_config(tmp_db):
    from engine import profiles, schema
    from engine.db import tx

    with tx() as conn:
        _seed_project(conn)
        _activate(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
                  groups=_base_groups())

    cfg = profiles.resolve_for_channel("ch-1")
    assert cfg.project_id == "proj-1"
    assert cfg["prompts"]["target_words"] == 130


def test_project_layer_overrides_the_workspace(tmp_db):
    from engine import profiles, schema
    from engine.db import tx

    with tx() as conn:
        _seed_project(conn)
        _activate(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
                  groups=_base_groups())
        _activate(conn, scope="project", scope_ref="proj-1",
                  groups={"prompts": {"target_words": 90}})

    cfg = profiles.resolve_for_channel("ch-1")
    assert cfg["prompts"]["target_words"] == 90
    assert cfg["prompts"]["temperature"] == 0.9      # untouched sibling survives
    assert cfg.sources["prompts.target_words"] == "project"
    assert cfg.sources["prompts.temperature"] == "workspace"


def test_item_override_applies_and_is_layered_last(tmp_db):
    from engine import profiles, schema
    from engine.db import tx
    from engine.states import State

    with tx() as conn:
        _seed_project(conn)
        _activate(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
                  groups=_base_groups())
        _activate(conn, scope="project", scope_ref="proj-1",
                  groups={"prompts": {"target_words": 90}})
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id="ch-1", batch_id="b1", title="T", angle="A",
            form_key="object_as_lens",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id="ch-1", topic_id="t1",
            state=State.TOPIC_PROPOSED.value, form_key="object_as_lens",
            profile_override={"prompts": {"target_words": 60}},
        ))

    cfg = profiles.resolve("v1")
    assert cfg["prompts"]["target_words"] == 60
    assert cfg.sources["prompts.target_words"] == "item"


def test_a_resolution_below_three_enabled_forms_is_refused(tmp_db):
    # Reachable by combining two individually valid layers, which is exactly why
    # validation runs here rather than only at edit time.
    import pytest

    from engine import profiles, schema
    from engine.db import tx
    from engine.profiles.config import ProfileError

    base = _base_groups()
    with tx() as conn:
        _seed_project(conn)
        _activate(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF, groups=base)
        _activate(conn, scope="project", scope_ref="proj-1",
                  groups={"forms": [{"key": f["key"], "enabled": False}
                                    for f in base["forms"][2:]]})

    with pytest.raises(ProfileError, match=">= 3 forms"):
        profiles.resolve_for_channel("ch-1")


def test_pin_interns_once_for_an_unchanged_config(tmp_db):
    from engine import profiles, schema
    from engine.db import tx

    with tx() as conn:
        _seed_project(conn)
        _activate(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
                  groups=_base_groups())
        first = profiles.pin(conn, "ch-1")
        again = profiles.pin(conn, "ch-1")
    assert first == again


def test_pick_form_avoids_the_cooldown_window(tmp_db):
    from engine import profiles

    cfg = _cfg(review={"form_cooldown": 2, "gate3_required": True})
    chosen = {profiles.pick_form(cfg, ["a"]) for _ in range(25)}
    assert chosen == {"b"}      # "a" is on cooldown, "c" is disabled


def test_pick_form_falls_back_when_cooldown_exceeds_the_pool(tmp_db):
    from engine import profiles

    cfg = _cfg(review={"form_cooldown": 10, "gate3_required": True})
    assert profiles.pick_form(cfg, ["a", "b"]) in {"a", "b"}


def test_editing_a_profile_does_not_move_an_in_flight_item(tmp_db):
    """Resolve-once, stated as a test.

    If config were re-read per tick, editing a prompt while a video sat in
    SCRIPTING would change the rules between the script pass and the revision
    pass, and the item's recorded provenance would be false.
    """
    from sqlalchemy import select

    from engine import profiles, schema
    from engine.db import tx
    from engine.states import State

    with tx() as conn:
        _seed_project(conn)
        _activate(conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF,
                  groups=_base_groups())
        pinned = profiles.pin(conn, "ch-1")
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id="ch-1", batch_id="b1", title="T", angle="A",
            form_key="object_as_lens",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id="ch-1", topic_id="t1",
            state=State.SCRIPTING.value, form_key="object_as_lens",
            effective_config_id=pinned,
        ))

    # Someone edits the project profile while v1 is mid-pipeline.
    with tx() as conn:
        _activate(conn, scope="project", scope_ref="proj-1",
                  groups={"prompts": {"target_words": 40}})

    with tx() as conn:
        still = conn.execute(
            select(schema.videos.c.effective_config_id)
            .where(schema.videos.c.id == "v1")
        ).scalar()
        stored = conn.execute(
            select(schema.effective_configs.c.config)
            .where(schema.effective_configs.c.id == still)
        ).scalar()

    assert still == pinned
    assert stored["prompts"]["target_words"] == 130
