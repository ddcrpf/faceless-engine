from __future__ import annotations

import copy
import json
import pathlib

import pytest

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "history_animation_golden.json"


def valid_cfg() -> dict:
    """The live config is by definition valid; mutate copies of it."""
    return copy.deepcopy(json.loads(GOLDEN.read_text(encoding="utf-8")))


def test_the_live_config_validates():
    from engine.profiles.validate import validate_effective

    validate_effective(valid_cfg())


def test_missing_required_key_is_rejected():
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    del cfg["voice"]
    with pytest.raises(ProfileError, match="missing keys"):
        validate_effective(cfg)


def test_fewer_than_three_enabled_forms_is_rejected():
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    for form in cfg["forms"][2:]:
        form["enabled"] = False
    with pytest.raises(ProfileError, match=">= 3 forms"):
        validate_effective(cfg)


def test_three_enabled_forms_is_accepted_even_with_others_disabled():
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    for form in cfg["forms"][3:]:
        form["enabled"] = False
    validate_effective(cfg)


def test_duplicate_form_keys_are_rejected():
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    cfg["forms"].append(dict(cfg["forms"][0]))
    with pytest.raises(ProfileError, match="duplicate form keys"):
        validate_effective(cfg)


def test_factcheck_without_tools_is_rejected():
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    cfg["factcheck_tools"] = []
    with pytest.raises(ProfileError, match="needs retrieval"):
        validate_effective(cfg)


def test_placeholder_voice_id_is_rejected():
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    cfg["voice"]["voice_id"] = "REPLACE_ME"
    with pytest.raises(ProfileError, match="placeholder"):
        validate_effective(cfg)


def test_missing_prompt_kind_is_rejected():
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    del cfg["prompts"]["factcheck"]
    with pytest.raises(ProfileError, match="missing prompt: factcheck"):
        validate_effective(cfg)


@pytest.mark.parametrize(
    "production",
    [
        {
            "language_pack": "english",
            "register": "friendly",
            "script_presentation": "roman",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 30,
            "hook_enabled": True,
        },
        {
            "language_pack": "hindi",
            "register": "",
            "script_presentation": "devanagari",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 30,
            "hook_enabled": True,
        },
        {
            "language_pack": "hindi",
            "register": "friendly",
            "script_presentation": "roman",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 30,
            "hook_enabled": True,
        },
        {
            "language_pack": "hindi",
            "register": "friendly",
            "script_presentation": "devanagari",
            "recipe_key": "planned_recipe",
            "target_duration_s": 30,
            "hook_enabled": True,
        },
        {
            "language_pack": "hindi",
            "register": "friendly",
            "script_presentation": "devanagari",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 0,
            "hook_enabled": True,
        },
        {
            "language_pack": "hindi",
            "register": "friendly",
            "script_presentation": "devanagari",
            "recipe_key": "illustrated_documentary",
            "target_duration_s": 30,
            "hook_enabled": 1,
        },
    ],
)
def test_invalid_complete_production_defaults_are_rejected(production):
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    cfg["production"] = production

    with pytest.raises(ProfileError, match="production"):
        validate_effective(cfg)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("music", "enabled"), "yes"),
        (("captions", "size_px"), "84"),
    ],
)
def test_malformed_creator_writable_media_settings_are_rejected(path, value):
    from engine.profiles.config import ProfileError
    from engine.profiles.validate import validate_effective

    cfg = valid_cfg()
    cfg["render"][path[0]][path[1]] = value

    with pytest.raises(ProfileError, match="render"):
        validate_effective(cfg)


def test_forms_given_as_a_dict_is_a_config_error_not_a_type_error():
    """A dict bypasses the keyed-list merge, so it must fail as configuration."""
    import pytest

    from engine.profiles.config import ProfileError
    from engine.profiles.validate import _validate_forms

    with pytest.raises(ProfileError, match="forms must be a list"):
        _validate_forms({"a": {"description": "A"}})
