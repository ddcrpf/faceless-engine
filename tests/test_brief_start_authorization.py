from __future__ import annotations

import datetime as dt
from dataclasses import replace

import pytest
from sqlalchemy import select

from tests.brief_start_helpers import (
    clear_previews,
    post_start,
    start_priced,
    unpriced_stage_bounds,
)

pytest_plugins = ("tests.brief_start_fixtures",)


def test_authorization_uses_the_durable_preview_not_a_mutated_caller_copy(
    start_client, monkeypatch
):
    _, db, draft_id = start_client

    monkeypatch.setattr(
        "engine.briefs.preview.estimate_stage_bounds", unpriced_stage_bounds
    )
    clear_previews(db)

    from engine.briefs.preview import preview_draft
    from engine.briefs.start import StartValidationError
    from engine.briefs.start_context import verify_start_authorization

    with db.tx() as conn:
        persisted = preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
        caller_copy = replace(persisted, unpriced_stages=[], problems=[])
        with pytest.raises(StartValidationError) as exc:
            verify_start_authorization(
                conn,
                actor_id="dev-user",
                draft_id=draft_id,
                expected_revision=4,
                operation_key="tampered-preview",
                maximum_cost_cents=2_000,
                preview=caller_copy,
            )

    assert "cost.unpriced_stage" in {problem.code for problem in exc.value.problems}


def test_equivalent_offset_expiries_are_compared_in_utc(priced_start_client):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    expiry_utc = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
    india = dt.timezone(dt.timedelta(hours=5, minutes=30))
    with db.tx() as conn:
        conn.execute(schema.channel_credentials.update().values(expires_at=expiry_utc))
        conn.execute(
            schema.project_connections.update().values(
                metadata={"expires_at": expiry_utc.astimezone(india).isoformat()}
            )
        )

    response = post_start(client, draft_id, key="offset-expiry")
    assert response.status_code == 201, response.json()


def test_invalid_projected_expiry_fails_closed(priced_start_client):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.project_connections.update().values(
                metadata={"expires_at": "not-a-timestamp"}
            )
        )

    response = post_start(client, draft_id, key="invalid-expiry")
    assert response.status_code == 422
    assert response.json()["detail"]["category"] == "reconnect_account"


@pytest.mark.parametrize("identity", ["", "   "])
def test_start_requires_meaningful_exact_account_identity(priced_start_client, identity):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.channel_credentials.update().values(
                metadata={"account_id": identity, "account_handle": "@railstories"}
            )
        )
        conn.execute(schema.project_connections.update().values(external_account_id=identity))

    response = post_start(client, draft_id, key=f"identity-{len(identity)}")
    assert response.status_code == 422
    assert response.json()["detail"]["category"] == "reconnect_account"


def test_start_requires_exact_publishing_capability(priced_start_client):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    readonly = "https://www.googleapis.com/auth/youtube.readonly"
    with db.tx() as conn:
        conn.execute(schema.channel_credentials.update().values(scopes=[readonly]))
        conn.execute(schema.project_connections.update().values(capabilities=[readonly]))

    response = post_start(client, draft_id, key="missing-publish-capability")
    assert response.status_code == 422
    assert response.json()["detail"]["category"] == "reconnect_account"


def test_start_requires_connection_capabilities_to_match_exactly(priced_start_client):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    upload = "https://www.googleapis.com/auth/youtube.upload"
    readonly = "https://www.googleapis.com/auth/youtube.readonly"
    with db.tx() as conn:
        conn.execute(schema.channel_credentials.update().values(scopes=[upload, readonly]))
        conn.execute(schema.project_connections.update().values(capabilities=[upload]))

    response = post_start(client, draft_id, key="capability-mismatch")
    assert response.status_code == 422
    assert response.json()["detail"]["category"] == "reconnect_account"


def test_closed_approval_contract_persists_conservative_effective_policy(
    priced_start_client,
):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == draft_id)
            .values(approval_override={"script": "conditional"})
        )

    started = start_priced(client, draft_id, key="approval-effective")
    with db.tx() as conn:
        snapshot = conn.execute(
            select(schema.production_starts.c.approval_snapshot).where(
                schema.production_starts.c.video_id == started["video_id"]
            )
        ).scalar_one()
    assert snapshot == {
        "policy": {"script": "conditional", "voice": "human", "render": "human"},
        "safeguards_preserved": True,
    }


@pytest.mark.parametrize(
    "override",
    [
        {"unknown_gate": "human"},
        {"script": "always"},
        {"script": True},
        {"safeguards_preserved": True},
    ],
)
def test_closed_approval_contract_rejects_unknown_keys_and_values(
    priced_start_client, override
):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == draft_id)
            .values(approval_override=override)
        )

    response = post_start(client, draft_id, key=f"invalid-approval-{len(str(override))}")
    assert response.status_code == 422
    assert response.json()["detail"]["category"] == "fix_the_brief"
    assert "approval.policy_invalid" in {
        problem["code"] for problem in response.json()["detail"]["problems"]
    }


def test_start_error_categories_name_rights_cost_and_preview_recovery(
    priced_start_client,
):
    client, db, draft_id, _ = priced_start_client

    from engine import schema

    cost = post_start(client, draft_id, key="cost-recovery", maximum=1)
    assert cost.status_code == 422
    assert cost.json()["detail"]["category"] == "adjust_cost"

    with db.tx() as conn:
        conn.execute(
            schema.production_draft_references.insert().values(
                id="rights-recovery-reference",
                draft_id=draft_id,
                source_kind="description",
                source_value="Permission is unresolved",
                intended_use="rights_review_required",
            )
        )
    rights = post_start(client, draft_id, key="rights-recovery")
    assert rights.status_code == 422
    assert rights.json()["detail"]["category"] == "review_source_rights"

    with db.tx() as conn:
        conn.execute(
            schema.production_draft_references.delete().where(
                schema.production_draft_references.c.id == "rights-recovery-reference"
            )
        )
        conn.execute(schema.draft_cost_previews.update().values(currency="EUR"))
    preview = post_start(client, draft_id, key="preview-recovery")
    assert preview.status_code == 422
    assert preview.json()["detail"]["category"] == "refresh_preview"


@pytest.mark.parametrize(
    "code",
    [
        "voice.language_unsupported",
        "captions.configuration_invalid",
        "music.configuration_invalid",
        "production.recipe_unsupported",
    ],
)
def test_actual_selection_failure_codes_use_selection_recovery(code):
    from api.routes.brief_starts import _category
    from engine.briefs.start import StartValidationError
    from engine.briefs.validation import BriefProblem

    error = StartValidationError(
        [
            BriefProblem(
                code=code,
                field="production",
                message="Selection unavailable.",
                recovery="Choose another selection",
            )
        ]
    )

    assert _category(error) == "selection_unavailable"
