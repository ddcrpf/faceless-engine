"""Route contracts for creative profiles.

Two properties matter as much as the happy path: a non-member must not learn a
project exists, and no internal identifier or implementation detail may reach
the product contract.
"""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")
    key = base64.urlsafe_b64encode(b"k" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")

    from engine import db
    db.reset_engine()
    db.create_all()

    from engine.db import tx
    from engine.profiles.importer import import_yaml_as_workspace
    with tx() as conn:
        import_yaml_as_workspace(conn, "history-animation")

    from api.app import app
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    db.reset_engine()


@pytest.fixture()
def project(client):
    r = client.post("/api/projects", json={
        "display_name": "Maple", "platform": "youtube", "timezone": "UTC",
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---------------------------------------------------------------- reading

def test_effective_config_reports_value_and_source_layer(client, project):
    r = client.get(f"/api/projects/{project}/profile")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["settings"]["prompts"]["target_words"] == 130
    assert body["sources"]["prompts.target_words"] == "workspace"
    assert body["scope"] == "project"


def test_effective_config_marks_which_fields_this_layer_overrides(client, project):
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 90}}, "note": "shorter"})
    body = client.get(f"/api/projects/{project}/profile").json()
    assert body["settings"]["prompts"]["target_words"] == 90
    assert body["sources"]["prompts.target_words"] == "project"
    assert body["overridden"]["prompts.target_words"] is True
    assert body["overridden"].get("prompts.temperature") is not True


def test_production_settings_accept_only_the_creator_visible_fields(client, project):
    r = client.put(
        f"/api/projects/{project}/profile",
        json={
            "groups": {
                "production": {
                    "language_pack": "hindi",
                    "register": "conversational",
                    "script_presentation": "devanagari",
                    "recipe_key": "illustrated_documentary",
                    "target_duration_s": 45,
                    "hook_enabled": True,
                }
            },
            "note": "video defaults",
        },
    )

    assert r.status_code == 200, r.text
    assert r.json()["settings"]["production"] == {
        "language_pack": "hindi",
        "register": "conversational",
        "script_presentation": "devanagari",
        "recipe_key": "illustrated_documentary",
        "target_duration_s": 45,
        "hook_enabled": True,
    }


def test_form_preview_reports_field_level_override_and_source_paths(client, project):
    r = client.post(
        f"/api/projects/{project}/profile/preview",
        json={
            "groups": {
                "forms": [
                    {
                        "key": "object_as_lens",
                        "description": "Lead with one revealing object.",
                        "enabled": True,
                    }
                ]
            }
        },
    )

    assert r.status_code == 200, r.text
    body = r.json()
    form = next(
        entry for entry in body["settings"]["forms"]
        if entry["key"] == "object_as_lens"
    )
    assert form["description"] == "Lead with one revealing object."
    assert form["enabled"] is True
    assert body["overridden"] == {
        "forms.object_as_lens.description": True,
        "forms.object_as_lens.enabled": True,
    }
    assert body["sources"]["forms.object_as_lens.description"] == "project"
    assert body["sources"]["forms.object_as_lens.enabled"] == "project"


def test_the_contract_carries_no_internal_identifiers(client, project):
    r = client.get(f"/api/projects/{project}/profile")
    assert r.status_code == 200, r.text
    assert r.json()["settings"], "a 404 or empty body would satisfy this test vacuously"
    raw = r.text
    for leak in ("profile_id", "active_version_id", "content_hash",
                 "creative_profile", "scope_ref", "niche_key"):
        assert leak not in raw, f"{leak} leaked into the product contract"


def test_the_contract_hides_worker_configuration_details(client, project):
    r = client.get(f"/api/projects/{project}/profile")
    assert r.status_code == 200, r.text
    raw = r.text
    for leak in ("voice_id", "model_id", "ken_burns", "Write a narration script"):
        assert leak not in raw, f"{leak} leaked into the product contract"


# ---------------------------------------------------------------- versions

def test_versions_list_newest_first_with_an_active_flag(client, project):
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 90}}, "note": "first"})
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 80}}, "note": "second"})
    body = client.get(f"/api/projects/{project}/profile/versions").json()
    assert [v["version"] for v in body["versions"]] == [2, 1]
    assert body["versions"][0]["active"] is True
    assert body["versions"][0]["note"] == "second"


def test_activating_an_earlier_version_restores_it(client, project):
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 90}}, "note": "v1"})
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 80}}, "note": "v2"})
    r = client.post(f"/api/projects/{project}/profile/versions/1/activate")
    assert r.status_code == 200, r.text
    settings = client.get(f"/api/projects/{project}/profile").json()["settings"]
    assert settings["prompts"]["target_words"] == 90


def test_comparing_two_versions_reports_changed_fields(client, project):
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 90}}, "note": "v1"})
    client.put(f"/api/projects/{project}/profile",
               json={"groups": {"prompts": {"target_words": 80}}, "note": "v2"})
    body = client.get(f"/api/projects/{project}/profile/compare?a=1&b=2").json()
    assert body["changed"] == [
        {"field": "prompts.target_words", "from": 90, "to": 80}
    ]


def test_comparing_form_versions_reports_only_creator_visible_form_fields(client, project):
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        for description, enabled, weight in (
            ("Follow one object.", True, 1.0),
            ("Follow one revealing object.", False, 0.4),
        ):
            store.create_version(
                conn,
                scope="project",
                scope_ref=project,
                groups={
                    "forms": [
                        {
                            "key": "object_as_lens",
                            "description": description,
                            "enabled": enabled,
                            "weight": weight,
                        }
                    ]
                },
                note="form comparison",
                created_by="dev-user",
            )

    r = client.get(f"/api/projects/{project}/profile/compare?a=1&b=2")

    assert r.status_code == 200, r.text
    assert r.json()["changed"] == [
        {
            "field": "forms.object_as_lens.description",
            "from": "Follow one object.",
            "to": "Follow one revealing object.",
        },
        {
            "field": "forms.object_as_lens.enabled",
            "from": True,
            "to": False,
        },
    ]
    assert "weight" not in r.text


def test_activating_a_version_that_does_not_exist_is_404(client, project):
    assert client.post(f"/api/projects/{project}/profile/versions/99/activate").status_code == 404


# ---------------------------------------------------------------- preview

def test_preview_returns_the_effect_without_saving(client, project):
    r = client.post(f"/api/projects/{project}/profile/preview",
                    json={"groups": {"prompts": {"target_words": 42}}})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["prompts"]["target_words"] == 42
    assert client.get(f"/api/projects/{project}/profile/versions").json()["versions"] == []


def test_an_edit_that_breaks_the_form_floor_is_refused_in_creator_language(client, project):
    base = client.get(f"/api/projects/{project}/profile").json()["settings"]["forms"]
    disabled = [{"key": f["key"], "enabled": False} for f in base[2:]]
    r = client.post(
        f"/api/projects/{project}/profile/preview",
        json={"groups": {"forms": disabled}},
    )
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail == "Keep at least three story structures enabled."
    # The engine's own text names an internal rule and a schema key:
    # "resolved config must define >= 3 forms (anti-template requirement)".
    for internal in ("resolved config", "anti-template", "ProfileError", "Traceback"):
        assert internal not in detail


# ---------------------------------------------------------------- isolation

def test_a_non_member_cannot_tell_the_project_exists(isolated):
    """A 403 would confirm the project exists, which is enough to enumerate."""
    outsider, project_id = isolated
    checks = (
        ("get", f"/api/projects/{project_id}/profile", None),
        ("get", f"/api/projects/{project_id}/profile/versions", None),
        ("put", f"/api/projects/{project_id}/profile", {"groups": {}}),
        ("post", f"/api/projects/{project_id}/profile/preview", {"groups": {}}),
        ("post", f"/api/projects/{project_id}/profile/versions/1/activate", None),
    )
    for method, path, body in checks:
        r = getattr(outsider, method)(path, **({"json": body} if body is not None else {}))
        assert r.status_code == 404, f"{method} {path} returned {r.status_code}"


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """A project owned by user-a, plus a client authenticated as user-b."""
    import os
    import secrets

    from itsdangerous import TimestampSigner

    from engine import schema

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'iso.db'}")
    monkeypatch.setenv("AUTH_MODE", "private_beta")
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("SECRET_KEY", secrets.token_urlsafe(32))
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://testserver/api/auth/google/callback")
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")

    from engine import db
    db.reset_engine()
    db.create_all()

    from engine.profiles.importer import import_yaml_as_workspace
    with db.tx() as conn:
        for user_id in ("user-a", "user-b"):
            conn.execute(schema.users.insert().values(
                id=user_id, email=f"{user_id}@example.com", display_name=user_id,
            ))
        conn.execute(schema.projects.insert().values(
            id="project-a", display_name="Project A", platform="youtube",
            timezone="UTC", status="active",
        ))
        conn.execute(schema.project_members.insert().values(
            id="member-a", project_id="project-a", user_id="user-a",
        ))
        import_yaml_as_workspace(conn, "history-animation")

    from api.app import app
    outsider = TestClient(app, raise_server_exceptions=True)
    signer = TimestampSigner(os.environ["SECRET_KEY"], salt="private-beta-session:v1")
    outsider.cookies.set("engine_session", signer.sign("user-b").decode())

    yield outsider, "project-a"
    db.reset_engine()


# ---------------------------------------------------------------- video scope

@pytest.fixture()
def video(client, project):
    """A project with a channel and one item parked at Gate 1."""
    from engine import schema
    from engine.db import tx

    with tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="ch1", niche_key="history-animation",
            project_id=project, platform_accounts={}, status="ready",
        ))
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id="ch1", batch_id="b1", title="T", angle="A",
            form_key="object_as_lens", cost_cents=0.0,
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id="ch1", topic_id="t1", state="topic_proposed",
            form_key="object_as_lens",
        ))
    return "v1"


def test_video_config_reports_inherited_values(client, video):
    r = client.get(f"/api/videos/{video}/profile")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == "video"
    assert body["settings"]["prompts"]["target_words"] == 130
    assert body["overridden"] == {}


def test_applying_an_override_changes_the_effective_value_and_pins_it(client, video):
    r = client.put(f"/api/videos/{video}/override",
                   json={"groups": {"prompts": {"target_words": 70}}})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["prompts"]["target_words"] == 70
    assert r.json()["overridden"]["prompts.target_words"] is True

    from sqlalchemy import select

    from engine import schema
    from engine.db import tx
    with tx() as conn:
        pin = conn.execute(
            select(schema.videos.c.effective_config_id)
            .where(schema.videos.c.id == video)
        ).scalar()
        stored = conn.execute(
            select(schema.effective_configs.c.config)
            .where(schema.effective_configs.c.id == pin)
        ).scalar()
    assert stored["prompts"]["target_words"] == 70, (
        "the override must be pinned, not merely returned"
    )


def test_video_form_override_reports_field_level_override_and_source_paths(client, video):
    r = client.put(
        f"/api/videos/{video}/override",
        json={
            "groups": {
                "forms": [
                    {
                        "key": "object_as_lens",
                        "description": "Frame the story through one object.",
                    }
                ]
            }
        },
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["overridden"] == {
        "forms.object_as_lens.description": True,
    }
    assert body["sources"]["forms.object_as_lens.description"] == "item"


def test_clearing_an_override_returns_to_inherited(client, video):
    client.put(f"/api/videos/{video}/override",
               json={"groups": {"prompts": {"target_words": 70}}})
    r = client.delete(f"/api/videos/{video}/override")
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["prompts"]["target_words"] == 130
    assert r.json()["overridden"] == {}


def test_an_override_that_breaks_a_floor_is_refused(client, video):
    base = client.get(f"/api/videos/{video}/profile").json()["settings"]["forms"]
    disabled = [{"key": f["key"], "enabled": False} for f in base[2:]]
    r = client.put(f"/api/videos/{video}/override", json={"groups": {"forms": disabled}})
    assert r.status_code == 422
    assert r.json()["detail"] == "Keep at least three story structures enabled."


def test_a_non_member_cannot_read_or_override_another_projects_video(isolated_video):
    outsider, video_id = isolated_video
    assert outsider.get(f"/api/videos/{video_id}/profile").status_code == 404
    assert outsider.put(f"/api/videos/{video_id}/override",
                        json={"groups": {}}).status_code == 404
    assert outsider.delete(f"/api/videos/{video_id}/override").status_code == 404


@pytest.fixture()
def isolated_video(isolated):
    from engine import schema
    from engine.db import tx

    outsider, project_id = isolated
    with tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch-a", display_name="ch-a", niche_key="history-animation",
            project_id=project_id, platform_accounts={}, status="ready",
        ))
        conn.execute(schema.topics.insert().values(
            id="t-a", channel_id="ch-a", batch_id="b", title="Secret", angle="A",
            form_key="object_as_lens", cost_cents=0.0,
        ))
        conn.execute(schema.videos.insert().values(
            id="v-a", channel_id="ch-a", topic_id="t-a", state="topic_proposed",
            form_key="object_as_lens",
        ))
    return outsider, "v-a"


# ------------------------------------------------- creator-facing projection


def _all_profile_reads(client, project, video):
    """Every endpoint that returns a configuration."""
    return [
        client.get(f"/api/projects/{project}/profile").text,
        client.post(
            f"/api/projects/{project}/profile/preview",
            json={"groups": {"prompts": {"target_words": 95}}},
        ).text,
        client.get(f"/api/videos/{video}/profile").text,
        client.put(
            f"/api/videos/{video}/override",
            json={"groups": {"prompts": {"target_words": 95}}},
        ).text,
        client.delete(f"/api/videos/{video}/override").text,
    ]


def test_no_profile_response_carries_prompts_or_provider_internals(
    client, project, video
):
    """The resolved config is the workers' input, not a product contract.

    It holds prompt bodies, provider model ids, and fact-check tool definitions.
    Hiding them in the frontend would leave them one curl away.
    """
    for body in _all_profile_reads(client, project, video):
        for internal in (
            "You are a researcher",   # prompts.topic
            "shot_plan",
            "temperature",
            "example_pool_cap",
            "elevenlabs",             # voice.provider
            "voice_id",
            "model_id",
            "stability",
            "flux-1.1-pro",           # visual.model
            "style_suffix",
            "seed_strategy",
            "factcheck_tools",
            "ken_burns",              # render.renderer
            "niche_key",
            "form_cooldown",
            "topic_batch_size",
        ):
            assert internal not in body, internal


def test_unwired_caption_fields_are_not_offered_as_controls(client, project):
    """Only what the renderer reads may appear as a caption setting.

    ken_burns.py consumes size_px and safe_area_bottom_pct and hard-codes the
    rest, so `style`, `font`, and `max_words_visible` would be dead controls.
    """
    settings = client.get(f"/api/projects/{project}/profile").json()["settings"]
    captions = settings["render"]["captions"]

    assert set(captions) == {"size_px", "safe_area_bottom_pct"}


def test_sources_describe_exactly_the_settings_that_are_returned(client, project):
    body = client.get(f"/api/projects/{project}/profile").json()

    def leaves(value, prefix=""):
        if isinstance(value, dict):
            out = set()
            for key, inner in value.items():
                out |= leaves(inner, f"{prefix}.{key}" if prefix else key)
            return out
        return {prefix}

    settings_paths = {
        path for path in leaves(body["settings"]) if not path.startswith("forms")
    }
    source_paths = {
        path for path in body["sources"] if not path.startswith("forms")
    }
    # Attribution a creator cannot see a value for is noise; a value with no
    # attribution makes a four-layer hierarchy unreadable.
    assert settings_paths == source_paths


@pytest.mark.parametrize(
    ("groups", "expected"),
    [
        ({"prompts": {"script": "Write it differently."}}, "script and prompt"),
        ({"voice": {"model_id": "eleven_v3"}}, "narrator and voice"),
        ({"visual": {"model": "some-other-model"}}, "visual provider"),
        ({"factcheck_tools": [{"type": "web", "name": "x"}]}, "fact-checking tools"),
        ({"publish": {"platforms": ["tiktok"]}}, "publishing settings"),
        ({"render": {"width": 720}}, "rendering and output"),
        ({"review": {"topic_batch_size": 50}}, "review and approval"),
    ],
)
def test_writing_an_internal_setting_is_refused_in_product_language(
    client, project, groups, expected
):
    """The boundary holds on write too.

    A read-only projection would still let a client store a prompt body it
    refuses to echo back.
    """
    r = client.put(
        f"/api/projects/{project}/profile", json={"groups": groups}
    )

    assert r.status_code == 422
    assert expected in r.json()["detail"].lower()


def test_a_creator_setting_still_round_trips(client, project):
    r = client.put(
        f"/api/projects/{project}/profile",
        json={"groups": {"prompts": {"target_words": 95}, "review": {"gate3_required": False}}},
    )

    assert r.status_code == 200
    settings = r.json()["settings"]
    assert settings["prompts"]["target_words"] == 95
    assert settings["review"]["gate3_required"] is False


def test_a_stored_version_with_internal_paths_can_still_be_restored(client, project):
    """The YAML importer writes internal paths. Replaying one is not a write.

    Filtering restore through the request-body guard would make a legitimate
    historical version unrestorable.
    """
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        store.create_version(
            conn, scope="project", scope_ref=project,
            groups={"prompts": {"temperature": 0.5, "target_words": 88}},
            note="written by the importer", created_by="dev-user",
        )
    versions = client.get(f"/api/projects/{project}/profile/versions").json()["versions"]
    latest = max(v["version"] for v in versions)

    r = client.post(f"/api/projects/{project}/profile/versions/{latest}/activate")

    assert r.status_code == 200
    assert r.json()["settings"]["prompts"]["target_words"] == 88
    assert "temperature" not in r.text


def test_compare_does_not_name_internal_fields(client, project):
    """A diff over stored versions would otherwise leak the field names."""
    from engine.db import tx
    from engine.profiles import store

    with tx() as conn:
        for temperature, words in ((0.5, 88), (0.9, 92)):
            store.create_version(
                conn, scope="project", scope_ref=project,
                groups={"prompts": {"temperature": temperature, "target_words": words}},
                note="importer", created_by="dev-user",
            )
    versions = client.get(f"/api/projects/{project}/profile/versions").json()["versions"]
    numbers = sorted(v["version"] for v in versions)[-2:]

    r = client.get(
        f"/api/projects/{project}/profile/compare",
        params={"a": numbers[0], "b": numbers[1]},
    )

    assert r.status_code == 200
    assert [c["field"] for c in r.json()["changed"]] == ["prompts.target_words"]
    assert "temperature" not in r.text
