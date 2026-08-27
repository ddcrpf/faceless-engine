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
