"""Merge rules, one test per rule in the spec's table plus the adversarial cases."""

from __future__ import annotations

import pytest


def merged(*layers):
    from engine.profiles.merge import merge_layers

    return merge_layers(list(layers))[0]


def sources_of(*layers):
    from engine.profiles.merge import merge_layers

    return merge_layers(list(layers))[1]


def test_scalar_child_wins():
    out = merged(("workspace", {"prompts": {"target_words": 130}}),
                 ("project", {"prompts": {"target_words": 90}}))
    assert out["prompts"]["target_words"] == 90


def test_prompt_body_is_replaced_wholesale():
    out = merged(("workspace", {"prompts": {"script": "old body"}}),
                 ("project", {"prompts": {"script": "new body"}}))
    assert out["prompts"]["script"] == "new body"


def test_dict_deep_merges_key_by_key():
    # Overriding one voice setting must not wipe its siblings.
    out = merged(("workspace", {"voice": {"settings": {"stability": 0.45, "speed": 1.0}}}),
                 ("project", {"voice": {"settings": {"stability": 0.6}}}))
    assert out["voice"]["settings"] == {"stability": 0.6, "speed": 1.0}


def test_plain_list_is_replaced_wholesale():
    out = merged(("workspace", {"publish": {"hashtags": ["history", "shorts"]}}),
                 ("project", {"publish": {"hashtags": ["finance"]}}))
    assert out["publish"]["hashtags"] == ["finance"]


def test_forms_merge_by_key_rather_than_replacing():
    # The adversarial case. A stream supplying a one-element forms list must not
    # collapse the project to one form -- that is how a config drops below the
    # three-form anti-template floor by accident.
    out = merged(
        ("workspace", {"forms": [{"key": "a", "weight": 1.0},
                                 {"key": "b", "weight": 1.0},
                                 {"key": "c", "weight": 1.0}]}),
        ("stream", {"forms": [{"key": "b", "weight": 0.2}]}),
    )
    assert [f["key"] for f in out["forms"]] == ["a", "b", "c"]
    assert out["forms"][1]["weight"] == 0.2


def test_forms_merge_adds_a_new_entry():
    out = merged(("workspace", {"forms": [{"key": "a"}]}),
                 ("project", {"forms": [{"key": "z", "description": "Z"}]}))
    assert [f["key"] for f in out["forms"]] == ["a", "z"]


def test_forms_merge_can_disable_without_erasing():
    out = merged(("workspace", {"forms": [{"key": "a", "description": "A"}]}),
                 ("project", {"forms": [{"key": "a", "enabled": False}]}))
    assert out["forms"] == [{"key": "a", "description": "A", "enabled": False}]


def test_form_entry_without_a_key_is_rejected():
    from engine.profiles.config import ProfileError

    with pytest.raises(ProfileError, match="form entry needs a 'key'"):
        merged(("workspace", {"forms": [{"key": "a"}]}),
               ("project", {"forms": [{"weight": 2.0}]}))


def test_sources_report_the_last_layer_to_write_each_field():
    src = sources_of(("workspace", {"prompts": {"target_words": 130, "temperature": 0.9}}),
                     ("project", {"prompts": {"target_words": 90}}))
    assert src["prompts.target_words"] == "project"
    assert src["prompts.temperature"] == "workspace"


def test_merging_does_not_mutate_the_input_layers():
    base = {"voice": {"settings": {"stability": 0.45}}}
    merged(("workspace", base), ("project", {"voice": {"settings": {"stability": 0.9}}}))
    assert base["voice"]["settings"]["stability"] == 0.45


def test_forms_are_attributed_entry_by_entry():
    """Per-field provenance is what makes a four-level hierarchy usable, and
    forms is the collection where layering is subtlest. Whole-list attribution
    told the user a stream owned forms it never touched."""
    src = sources_of(
        ("workspace", {"forms": [{"key": "a", "description": "A", "weight": 1.0},
                                 {"key": "b", "description": "B", "weight": 1.0},
                                 {"key": "c", "description": "C", "weight": 1.0}]}),
        ("stream", {"forms": [{"key": "b", "weight": 0.2}]}),
    )
    assert src["forms"] == "workspace"
    assert src["forms.a"] == "workspace"
    assert src["forms.a.description"] == "workspace"
    assert src["forms.c.weight"] == "workspace"
    assert src["forms.b.weight"] == "stream"
    assert src["forms.b.description"] == "workspace", "an untouched field keeps its owner"


def test_a_form_added_by_a_child_layer_is_attributed_to_it():
    src = sources_of(("workspace", {"forms": [{"key": "a", "description": "A"}]}),
                     ("project", {"forms": [{"key": "z", "description": "Z"}]}))
    assert src["forms.a.description"] == "workspace"
    assert src["forms.z.description"] == "project"
