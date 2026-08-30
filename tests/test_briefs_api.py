"""Contracts for the production-draft product API.

Two properties matter as much as the happy path. A non-member must not be able
to tell a draft exists, and no response may carry credentials, provider
identifiers, or another project's content.

The preview route is deliberately not a way around Task 5: unenforced paid
stages stay unpriced there, and the API reports that rather than smoothing it
into a number a creator could authorize.
"""

from __future__ import annotations

import json
import struct
import zlib

import pytest
from sqlalchemy import select


def _png_bytes() -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    return (
        signature
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\0\0\0\0"))
        + chunk(b"IEND", b"")
    )

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def api(tmp_path, monkeypatch, fake_storage):
    """An authenticated member, one project with an imported profile, one draft."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'briefs.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from fastapi.testclient import TestClient

    from engine import db, schema
    from engine.profiles.importer import import_yaml_as_workspace

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.users.insert().values(
                id="dev-user", email="dev@example.com", display_name="Dev"
            )
        )
        conn.execute(
            schema.projects.insert().values(
                id="project-1", display_name="Salt histories", platform="youtube",
                timezone="UTC", status="active", monthly_budget_cents=50_000,
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="member-1", project_id="project-1", user_id="dev-user"
            )
        )
        conn.execute(
            schema.project_streams.insert().values(
                id="stream-1", project_id="project-1", key="youtube_short",
                enabled=True, settings={},
            )
        )
        conn.execute(
            schema.channels.insert().values(
                id="ch1", display_name="Channel One", niche_key="history-animation",
                platform_accounts={}, project_id="project-1", status="ready",
            )
        )
        conn.execute(
            schema.channel_credentials.insert().values(
                channel_id="ch1", platform="youtube",
                ciphertext=b"credential-ciphertext", nonce=b"credential-nonce",
                key_version="v1",
                metadata={"account_id": "UC-1", "account_handle": "@one"},
                status="connected", scopes=["upload"],
            )
        )
        import_yaml_as_workspace(conn, "history-animation")

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as client:
        yield client
    db.reset_engine()


@pytest.fixture()
def draft(api):
    response = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": "draft-1"},
        json={"brief": {"core_idea": "भारत की पहली रेल"}},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _become(monkeypatch, user_id):
    from api import auth
    from engine.authentication import CurrentUser

    monkeypatch.setattr(
        auth, "dev_current_user",
        lambda: CurrentUser(id=user_id, email=f"{user_id}@example.com", display_name=None),
    )


def _second_project(client):
    """Another project the same member owns, for duplicate-target coverage."""
    from engine import db, schema

    with db.tx() as conn:
        conn.execute(
            schema.projects.insert().values(
                id="project-2", display_name="Second project", platform="youtube",
                timezone="UTC", status="active",
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="member-2", project_id="project-2", user_id="dev-user"
            )
        )
    return "project-2"


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


def test_non_member_cannot_discover_draft(api, draft, monkeypatch):
    _become(monkeypatch, "outsider")

    assert api.get(f"/api/drafts/{draft}").status_code == 404
    assert api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "outsider-edit"},
        json={"expected_revision": 1, "working_title": "Stolen"},
    ).status_code == 404


def test_non_member_cannot_reach_any_draft_route(api, draft, monkeypatch):
    _become(monkeypatch, "outsider")
    key = {"Idempotency-Key": "outsider"}

    assert api.get("/api/projects/project-1/drafts").status_code == 404
    assert api.get("/api/projects/project-1/draft-options").status_code == 404
    assert api.post(
        "/api/projects/project-1/drafts", headers=key, json={"brief": {"core_idea": "x"}}
    ).status_code == 404
    assert api.post(
        f"/api/drafts/{draft}/archive", headers=key, json={"expected_revision": 1}
    ).status_code == 404
    assert api.post(
        f"/api/drafts/{draft}/duplicate", headers=key, json={}
    ).status_code == 404
    assert api.post(f"/api/drafts/{draft}/validate").status_code == 404
    assert api.post(f"/api/drafts/{draft}/preview").status_code == 404


def test_draft_routes_require_authentication(api, draft, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    assert api.get(f"/api/drafts/{draft}").status_code == 401
    assert api.get("/api/projects/project-1/drafts").status_code == 401
    assert api.post(f"/api/drafts/{draft}/preview").status_code == 401


# ---------------------------------------------------------------------------
# Create, read, list
# ---------------------------------------------------------------------------


def test_partial_create_returns_effective_inheritance(api):
    response = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": "draft-partial"},
        json={"brief": {"core_idea": "भारत की पहली रेल"}},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["revision"] == 1
    assert body["status"] == "editable"
    assert body["effective"]["sources"]
    assert body["effective"]["settings"]


def test_create_replays_on_the_same_operation_key(api):
    headers = {"Idempotency-Key": "draft-replay"}
    payload = {"brief": {"core_idea": "नमक"}}

    first = api.post("/api/projects/project-1/drafts", headers=headers, json=payload)
    second = api.post("/api/projects/project-1/drafts", headers=headers, json=payload)

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]


def test_create_replay_returns_the_original_result_after_a_later_edit(api):
    headers = {"Idempotency-Key": "create-snapshot"}
    first = api.post(
        "/api/projects/project-1/drafts",
        headers=headers,
        json={"working_title": "Original", "brief": {"core_idea": "नमक"}},
    )
    draft_id = first.json()["id"]
    changed = api.patch(
        f"/api/drafts/{draft_id}",
        headers={"Idempotency-Key": "create-snapshot-later-edit"},
        json={"expected_revision": 1, "working_title": "Changed later"},
    )
    replay = api.post(
        "/api/projects/project-1/drafts",
        headers=headers,
        json={"working_title": "Original", "brief": {"core_idea": "नमक"}},
    )

    assert first.status_code == 201
    assert changed.status_code == 200
    assert replay.status_code == 201
    assert replay.json()["id"] == draft_id
    assert replay.json()["revision"] == 1
    assert replay.json()["working_title"] == "Original"


def test_a_different_body_on_the_same_key_conflicts(api):
    headers = {"Idempotency-Key": "draft-clash"}
    api.post(
        "/api/projects/project-1/drafts", headers=headers,
        json={"brief": {"core_idea": "one"}},
    )

    response = api.post(
        "/api/projects/project-1/drafts", headers=headers,
        json={"brief": {"core_idea": "two"}},
    )

    assert response.status_code == 409


def test_reading_a_draft_returns_it_with_attribution(api, draft):
    response = api.get(f"/api/drafts/{draft}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == draft
    assert body["project_id"] == "project-1"
    assert body["brief"]["core_idea"] == "भारत की पहली रेल"
    assert body["effective"]["sources"]


def test_listing_returns_only_this_projects_drafts(api, draft, monkeypatch):
    other = _second_project(api)
    api.post(
        f"/api/projects/{other}/drafts",
        headers={"Idempotency-Key": "other-draft"},
        json={"brief": {"core_idea": "somebody else's idea"}, "working_title": "Elsewhere"},
    )

    body = api.get("/api/projects/project-1/drafts").json()

    assert [item["id"] for item in body["drafts"]] == [draft]
    assert "Elsewhere" not in json.dumps(body)


# ---------------------------------------------------------------------------
# Update, archive, duplicate
# ---------------------------------------------------------------------------


def test_update_advances_the_revision(api, draft):
    response = api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "edit-1"},
        json={"expected_revision": 1, "working_title": "The first railway"},
    )

    assert response.status_code == 200
    assert response.json()["revision"] == 2
    assert response.json()["working_title"] == "The first railway"


def test_update_replay_returns_the_original_result_after_a_later_edit(api, draft):
    headers = {"Idempotency-Key": "update-snapshot"}
    first = api.patch(
        f"/api/drafts/{draft}",
        headers=headers,
        json={"expected_revision": 1, "working_title": "First edit"},
    )
    changed = api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "update-snapshot-later-edit"},
        json={"expected_revision": 2, "working_title": "Second edit"},
    )
    replay = api.patch(
        f"/api/drafts/{draft}",
        headers=headers,
        json={"expected_revision": 1, "working_title": "First edit"},
    )

    assert first.status_code == 200
    assert changed.status_code == 200
    assert replay.status_code == 200
    assert replay.json()["revision"] == 2
    assert replay.json()["working_title"] == "First edit"


def test_archive_replay_returns_the_recorded_result_not_a_reread(api, draft):
    """Archive must answer with what its operation recorded, like every other
    mutation.

    An archived draft is terminal today -- update, archive, and reference
    changes all require `status == "editable"` -- so no product path can make a
    re-read diverge from the recorded result. The divergence is therefore
    written directly to the row: without it this route's behaviour is
    indistinguishable from the correct one, and the inconsistency would only
    surface the day something makes an archived draft mutable again.
    """
    from engine import db, schema

    headers = {"Idempotency-Key": "archive-snapshot"}
    first = api.post(
        f"/api/drafts/{draft}/archive", headers=headers, json={"expected_revision": 1}
    )
    assert first.status_code == 200
    assert first.json()["working_title"] is None

    with db.tx() as conn:
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == draft)
            .values(working_title="Renamed after archiving")
        )

    replay = api.post(
        f"/api/drafts/{draft}/archive", headers=headers, json={"expected_revision": 1}
    )

    assert replay.status_code == 200
    assert replay.json() == first.json()


def test_update_against_a_stale_revision_reports_the_current_one(api, draft):
    api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "edit-a"},
        json={"expected_revision": 1, "working_title": "First"},
    )

    response = api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "edit-b"},
        json={"expected_revision": 1, "working_title": "Second"},
    )

    assert response.status_code == 409
    assert response.json()["detail"]["latest_revision"] == 2


def test_archiving_makes_a_draft_read_only(api, draft):
    archived = api.post(
        f"/api/drafts/{draft}/archive",
        headers={"Idempotency-Key": "archive-1"},
        json={"expected_revision": 1},
    )

    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"

    blocked = api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "edit-after-archive"},
        json={"expected_revision": 2, "working_title": "Too late"},
    )
    assert blocked.status_code == 409


def test_duplicating_creates_an_independent_editable_draft(api, draft):
    response = api.post(
        f"/api/drafts/{draft}/duplicate",
        headers={"Idempotency-Key": "duplicate-1"},
        json={},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["id"] != draft
    assert body["revision"] == 1
    assert body["status"] == "editable"
    assert body["brief"]["core_idea"] == "भारत की पहली रेल"


def test_duplicate_replay_returns_the_original_result_after_a_later_edit(api, draft):
    headers = {"Idempotency-Key": "duplicate-snapshot"}
    first = api.post(f"/api/drafts/{draft}/duplicate", headers=headers, json={})
    duplicate_id = first.json()["id"]
    changed = api.patch(
        f"/api/drafts/{duplicate_id}",
        headers={"Idempotency-Key": "duplicate-snapshot-later-edit"},
        json={"expected_revision": 1, "working_title": "Changed copy"},
    )
    replay = api.post(f"/api/drafts/{draft}/duplicate", headers=headers, json={})

    assert first.status_code == 201
    assert changed.status_code == 200
    assert replay.status_code == 201
    assert replay.json()["id"] == duplicate_id
    assert replay.json()["revision"] == 1
    assert replay.json()["working_title"] is None


def test_duplicating_into_a_project_the_member_does_not_belong_to_is_not_found(
    api, draft
):
    from engine import db, schema

    with db.tx() as conn:
        conn.execute(
            schema.projects.insert().values(
                id="project-x", display_name="Someone else", platform="youtube",
                timezone="UTC", status="active",
            )
        )

    response = api.post(
        f"/api/drafts/{draft}/duplicate",
        headers={"Idempotency-Key": "duplicate-x"},
        json={"target_project_id": "project-x"},
    )

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Request boundaries
# ---------------------------------------------------------------------------


def test_mutations_require_an_idempotency_key(api, draft):
    assert api.post(
        "/api/projects/project-1/drafts", json={"brief": {"core_idea": "x"}}
    ).status_code == 422
    assert api.patch(
        f"/api/drafts/{draft}", json={"expected_revision": 1, "working_title": "x"}
    ).status_code == 422
    assert api.post(
        f"/api/drafts/{draft}/archive", json={"expected_revision": 1}
    ).status_code == 422
    assert api.post(f"/api/drafts/{draft}/duplicate", json={}).status_code == 422


def test_updates_require_an_expected_revision(api, draft):
    response = api.patch(
        f"/api/drafts/{draft}",
        headers={"Idempotency-Key": "no-revision"},
        json={"working_title": "x"},
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"brief": {"core_idea": "x"}, "unknown_field": 1},
        {"working_title": "x" * 500},
        {"stream_key": "not_a_stream"},
        {"max_authorized_cost_cents": -1},
        {"max_authorized_cost_cents": "many"},
        {"brief": "not an object"},
    ],
)
def test_unsafe_or_unknown_input_is_refused(api, payload):
    response = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": "bad-input"},
        json=payload,
    )

    assert response.status_code == 422


@pytest.mark.parametrize("field", ["key_points", "exclusions"])
def test_brief_list_entries_are_bounded(api, field):
    response = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": f"oversize-{field}"},
        json={"brief": {field: ["x" * 2_001]}},
    )

    assert response.status_code == 422


def test_only_producible_streams_are_accepted(api):
    good = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": "stream-ok"},
        json={"stream_key": "youtube_short", "brief": {"core_idea": "x"}},
    )
    bad = api.post(
        "/api/projects/project-1/drafts",
        headers={"Idempotency-Key": "stream-bad"},
        json={"stream_key": "youtube_longform", "brief": {"core_idea": "x"}},
    )

    assert good.status_code == 201
    assert bad.status_code == 422


# ---------------------------------------------------------------------------
# Options, validate, preview
# ---------------------------------------------------------------------------


def test_draft_options_offer_only_supported_choices(api):
    response = api.get("/api/projects/project-1/draft-options")

    assert response.status_code == 200
    body = response.json()
    assert [item["key"] for item in body["recipes"]] == ["illustrated_documentary"]
    assert {item["key"] for item in body["language_packs"]} == {"hindi", "hinglish"}
    assert all(stream["key"] == "youtube_short" for stream in body["streams"])


def test_validate_reports_creator_problems_without_starting_anything(api, draft):
    from engine import db, schema

    response = api.post(f"/api/drafts/{draft}/validate")

    assert response.status_code == 200
    body = response.json()
    assert body["startable"] is False
    codes = {problem["code"] for problem in body["problems"]}
    assert codes
    for problem in body["problems"]:
        assert set(problem) == {"code", "field", "message", "recovery"}

    with db.tx() as conn:
        videos = conn.execute(select(schema.videos)).all()
    assert videos == []


def test_validate_keeps_description_reference_provenance(api, draft):
    added = api.post(
        f"/api/drafts/{draft}/references",
        headers={"Idempotency-Key": "description-provenance"},
        json={
            "expected_revision": 1,
            "source_kind": "description",
            "source_value": "A creator-owned research note",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
    )
    validated = api.post(f"/api/drafts/{draft}/validate")

    assert added.status_code == 201
    assert validated.status_code == 200
    assert "references.provenance_required" not in {
        item["code"] for item in validated.json()["problems"]
    }


def test_validate_keeps_uploaded_reference_provenance(api, draft):
    added = api.post(
        f"/api/drafts/{draft}/references/upload",
        headers={"Idempotency-Key": "upload-provenance"},
        data={
            "expected_revision": "1",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": ("source.png", _png_bytes(), "image/png")},
    )
    validated = api.post(f"/api/drafts/{draft}/validate")

    assert added.status_code == 201
    assert validated.status_code == 200
    assert "references.provenance_required" not in {
        item["code"] for item in validated.json()["problems"]
    }


def test_preview_is_authorizable_once_every_stage_has_an_enforced_unit(api, draft):
    """Enforcement, not relaxation, is why a preview can authorize now.

    This asserted the opposite while nothing bounded a stage's spend. The
    property being protected was never "always refuse" -- it was "carry the
    estimator's verdict through" -- and the companion test below still proves
    that half.
    """
    response = api.post(f"/api/drafts/{draft}/preview")

    assert response.status_code == 200
    body = response.json()
    assert body["unpriced_stages"] == []
    assert body["authorizable"] is True
    assert all(stage["priced"] for stage in body["stages"])
    assert body["high_cents"] > 0


def test_preview_reports_an_unpriced_stage_rather_than_authorizing(api, draft):
    """Presenting a total as authorizable would grant what the estimator refused.

    The unpriced state is induced through real project configuration -- a
    fact-check tool with no documented usage ceiling puts the pass spend limit
    out of reach -- because the route deliberately offers no way to pass
    pricing in over HTTP.
    """
    from engine import db
    from engine.profiles import store

    with db.tx() as conn:
        version = store.create_version(
            conn, scope="project", scope_ref="project-1",
            groups={"factcheck_tools": [
                {"type": "web_search_20260209", "name": "web_search"}
            ]},
            note="unbounded research budget", created_by="dev-user",
        )
        profile = store.ensure_profile(conn, scope="project", scope_ref="project-1")
        store.activate(conn, profile_id=profile, version_id=version)

    body = api.post(f"/api/drafts/{draft}/preview").json()

    assert "factcheck" in body["unpriced_stages"]
    assert body["authorizable"] is False
    for stage in body["stages"]:
        if not stage["priced"]:
            assert stage["unpriced_reason"]


def test_preview_records_no_spend(api, draft):
    from engine import db, schema

    api.post(f"/api/drafts/{draft}/preview")

    with db.tx() as conn:
        costs = conn.execute(select(schema.cost_events)).all()
        previews = conn.execute(select(schema.draft_cost_previews)).all()

    assert costs == []
    assert len(previews) == 1


def test_repeated_previews_of_an_unchanged_draft_replay(api, draft):
    first = api.post(f"/api/drafts/{draft}/preview").json()
    second = api.post(f"/api/drafts/{draft}/preview").json()

    assert first["created_at"] == second["created_at"]


# ---------------------------------------------------------------------------
# Response safety
# ---------------------------------------------------------------------------


_FORBIDDEN = (
    "ciphertext",
    "nonce",
    "token",
    "voice_id",
    "model_id",
    "effective_config_id",
    "Traceback",
    "sqlalchemy",
    "credential-ciphertext",
    "credential-nonce",
    "eleven_multilingual",
    "flux-1.1-pro",
    "ken_burns",
)


def test_no_route_leaks_credentials_provider_identity_or_traces(api, draft, monkeypatch):
    other = _second_project(api)
    api.post(
        f"/api/projects/{other}/drafts",
        headers={"Idempotency-Key": "other-secret-draft"},
        json={"brief": {"core_idea": "a private idea"}, "working_title": "Private title"},
    )

    responses = [
        api.get(f"/api/drafts/{draft}"),
        api.get("/api/projects/project-1/drafts"),
        api.get("/api/projects/project-1/draft-options"),
        api.post(f"/api/drafts/{draft}/validate"),
        api.post(f"/api/drafts/{draft}/preview"),
        api.post(
            "/api/projects/project-1/drafts",
            headers={"Idempotency-Key": "safety-create"},
            json={"brief": {"core_idea": "safe"}},
        ),
        api.patch(
            f"/api/drafts/{draft}",
            headers={"Idempotency-Key": "safety-edit"},
            json={"expected_revision": 1, "working_title": "Safe"},
        ),
        api.post(
            f"/api/drafts/{draft}/duplicate",
            headers={"Idempotency-Key": "safety-duplicate"},
            json={},
        ),
    ]

    for response in responses:
        assert response.status_code < 500, response.text
        body = response.text
        for needle in _FORBIDDEN:
            assert needle not in body, f"{needle} leaked from {response.request.url}"
        assert "Private title" not in body
        assert "a private idea" not in body


def test_an_internal_failure_does_not_return_a_stack_trace(api, draft, monkeypatch):
    from engine.briefs import preview as preview_mod

    def explode(*args, **kwargs):
        raise RuntimeError("psycopg2.OperationalError: host=secret-db user=admin")

    monkeypatch.setattr(preview_mod, "preview_draft", explode)

    response = api.post(f"/api/drafts/{draft}/preview")

    assert response.status_code == 409
    body = response.text
    assert "secret-db" not in body
    assert "Traceback" not in body
    assert "OperationalError" not in body
