"""Merge semantics for a draft patch, and the video-level music choice.

A `PATCH` used to replace `brief` wholesale, so a partial send silently dropped
every field it did not mention. Four rules now hold together, and the fourth is
the reason the other three are worth stating separately: an omitted field and
an explicitly null one mean different things and must not collapse into each
other.

Music is the one creative override this flow can genuinely save. It is a
closed choice -- on, off, or inherited -- written through the profile-override
path the estimator already resolves, never a free-form configuration path a
client could post.
"""

from __future__ import annotations

import pytest

pytest_plugins = ("tests.brief_api_fixtures",)


def _patch(api, draft, revision, body, *, key):
    return api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": key},
        json={"expected_revision": revision, **body},
    )


@pytest.fixture()
def filled(api, draft):
    """A draft with several brief fields and a title already saved."""
    response = _patch(
        api, draft, 1,
        {
            "working_title": "पहली रेल",
            "stream_key": "youtube_short",
            "max_authorized_cost_cents": 900,
            "brief": {
                "core_idea": "भारत की पहली रेल",
                "angle": "यात्रियों की नज़र से",
                "language_pack": "hindi",
                "key_points": ["1853", "बोरी बंदर"],
            },
        },
        key="fill",
    )
    assert response.status_code == 200, response.text
    return draft, response.json()["revision"]


# ---------------------------------------------------------------------------
# The four merge rules
# ---------------------------------------------------------------------------


def test_an_omitted_top_level_field_is_left_alone(api, filled):
    draft, revision = filled

    response = _patch(api, draft, revision, {"working_title": "नई रेल"}, key="rule-1")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["working_title"] == "नई रेल"
    assert body["stream_key"] == "youtube_short"
    assert body["max_authorized_cost_cents"] == 900
    assert body["brief"]["core_idea"] == "भारत की पहली रेल"


def test_an_omitted_brief_child_is_left_alone(api, filled):
    draft, revision = filled

    response = _patch(
        api, draft, revision, {"brief": {"core_idea": "भारत की पहली रेल।"}}, key="rule-2"
    )

    assert response.status_code == 200, response.text
    brief = response.json()["brief"]
    assert brief["core_idea"] == "भारत की पहली रेल।"
    assert brief["angle"] == "यात्रियों की नज़र से"
    assert brief["language_pack"] == "hindi"
    assert brief["key_points"] == ["1853", "बोरी बंदर"]


def test_an_explicit_null_clears_that_field_and_only_that_field(api, filled):
    draft, revision = filled

    response = _patch(
        api, draft, revision,
        {"working_title": None, "brief": {"angle": None}},
        key="rule-3",
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["working_title"] is None
    assert body["brief"].get("angle") is None
    assert body["brief"]["core_idea"] == "भारत की पहली रेल"
    assert body["max_authorized_cost_cents"] == 900


def test_a_partial_brief_is_merged_rather_than_replacing_the_whole_brief(api, filled):
    draft, revision = filled

    response = _patch(
        api, draft, revision, {"brief": {"audience_outcome": "दर्शक समझें"}}, key="rule-4"
    )

    assert response.status_code == 200, response.text
    brief = response.json()["brief"]
    assert brief["audience_outcome"] == "दर्शक समझें"
    assert set(brief) >= {"core_idea", "angle", "language_pack", "key_points"}
    # And the persisted draft agrees with what the mutation returned.
    assert api.get(f"/api/drafts/{draft}").json()["brief"] == brief


def test_an_explicitly_null_brief_clears_the_whole_brief(api, filled):
    draft, revision = filled

    response = _patch(api, draft, revision, {"brief": None}, key="null-brief")

    assert response.status_code == 200, response.text
    assert response.json()["brief"] == {}
    assert response.json()["working_title"] == "पहली रेल"


def test_a_merged_patch_still_refuses_a_stale_revision(api, filled):
    draft, revision = filled

    stale = _patch(api, draft, revision - 1, {"brief": {"angle": "x"}}, key="stale")

    assert stale.status_code == 409
    assert stale.json()["detail"]["latest_revision"] == revision


# ---------------------------------------------------------------------------
# Video-level music
# ---------------------------------------------------------------------------


def test_music_can_be_turned_off_for_one_video(api, draft):
    response = _patch(api, draft, 1, {"music_enabled": False}, key="music-off")

    assert response.status_code == 200, response.text
    assert response.json()["music_enabled"] is False
    assert (
        api.get(f"/api/drafts/{draft}").json()["effective"]["settings"]["render"]["music"][
            "enabled"
        ]
        is False
    )


def test_music_returns_to_the_inherited_setting_when_cleared(api, draft):
    off = _patch(api, draft, 1, {"music_enabled": False}, key="music-off")
    inherited = api.get(f"/api/drafts/{draft}").json()

    cleared = _patch(
        api, draft, off.json()["revision"], {"music_enabled": None}, key="music-clear"
    )

    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["music_enabled"] is None
    reread = api.get(f"/api/drafts/{draft}").json()
    assert reread["effective"]["settings"]["render"]["music"]["enabled"] is True
    assert inherited["effective"]["settings"]["render"]["music"]["enabled"] is False


def test_the_music_choice_survives_an_unrelated_patch(api, draft):
    off = _patch(api, draft, 1, {"music_enabled": False}, key="music-off")

    later = _patch(
        api, draft, off.json()["revision"], {"working_title": "रेल"}, key="music-keep"
    )

    assert later.status_code == 200, later.text
    assert later.json()["music_enabled"] is False


def test_a_client_cannot_post_a_free_form_profile_override(api, draft):
    for body in (
        {"profile_override": {"voice": {"model_id": "eleven_multilingual_v2"}}},
        {"profile_override": {"render": {"music": {"enabled": False}}}},
        {"music_enabled": {"render": {"music": {"enabled": False}}}},
        {"music_enabled": "off"},
    ):
        response = _patch(api, draft, 1, body, key=f"forbidden-{len(str(body))}")
        assert response.status_code == 422, (body, response.text)


def test_the_music_choice_reaches_the_estimator_and_the_start_checks(api, draft):
    _patch(api, draft, 1, {"music_enabled": False}, key="music-off")

    preview = api.post(f"/api/drafts/{draft}/preview")
    validated = api.post(f"/api/drafts/{draft}/validate")

    assert preview.status_code == 200, preview.text
    assert validated.status_code == 200, validated.text
    assert "music.configuration_invalid" not in {
        item["code"] for item in validated.json()["problems"]
    }
