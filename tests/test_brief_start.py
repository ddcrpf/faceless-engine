from __future__ import annotations

import datetime as dt
import json

import pytest
from sqlalchemy import func, select

from tests.brief_start_helpers import (
    activate_profile,
    clear_previews,
    post_start,
    start_priced,
    unpriced_stage_bounds,
)

pytest_plugins = ("tests.brief_start_fixtures",)


def test_public_start_refuses_current_unpriced_paid_stages_and_preserves_draft(
    start_client, monkeypatch
):
    client, db, draft_id = start_client

    def forbidden(*args, **kwargs):
        raise AssertionError("start must not call a provider")

    monkeypatch.setattr("engine.llm.AnthropicLLM.complete", forbidden)
    monkeypatch.setattr(
        "engine.briefs.preview.estimate_stage_bounds", unpriced_stage_bounds
    )
    clear_previews(db)
    response = post_start(client, draft_id, key="start-public")

    assert response.status_code == 422
    assert {problem["code"] for problem in response.json()["detail"]["problems"]} >= {
        "cost.unpriced_stage"
    }
    from engine import schema

    with db.tx() as conn:
        draft = conn.execute(select(schema.production_drafts)).one()
        assert draft.status == "editable"
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 0
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 0
        )
        assert (
            conn.execute(select(func.count()).select_from(schema.draft_operations)).scalar_one()
            == 0
        )
        assert conn.execute(select(func.count()).select_from(schema.cost_events)).scalar_one() == 0


def test_public_start_revalidates_all_mutable_safeguards_in_its_transaction(
    start_client, monkeypatch
):
    client, db, draft_id = start_client

    from engine import schema

    monkeypatch.setattr(
        "engine.briefs.preview.estimate_stage_bounds", unpriced_stage_bounds
    )
    clear_previews(db)

    with db.tx() as conn:
        conn.execute(schema.projects.update().values(status="paused"))
        conn.execute(schema.channels.update().values(status="paused"))
        conn.execute(schema.project_streams.update().values(enabled=False))
        conn.execute(
            schema.channel_credentials.update().values(
                expires_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)
            )
        )
        conn.execute(
            schema.project_connections.update().values(external_account_id="different-account")
        )
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == draft_id)
            .values(approval_override={"safeguards_preserved": False})
        )
        conn.execute(
            schema.production_draft_references.insert().values(
                id="reference-review",
                draft_id=draft_id,
                source_kind="description",
                source_value="A source that still needs review",
                intended_use="rights_review_required",
            )
        )
        conn.execute(
            schema.budget_overruns.insert().values(
                channel_id="channel-project-1",
                kind="monthly",
                limit_cents=50_000,
                spent_cents=50_001,
            )
        )

    response = post_start(client, draft_id, key="start-revalidate")
    assert response.status_code == 422
    codes = {problem["code"] for problem in response.json()["detail"]["problems"]}
    assert {
        "project.inactive",
        "destination.stream_disabled",
        "destination.account_project_mismatch",
        "destination.account_expired",
        "references.rights_review_required",
        "approval.policy_invalid",
        "budget.start_unavailable",
        "production.channel_unavailable",
        "cost.unpriced_stage",
    } <= codes
    with db.tx() as conn:
        assert conn.execute(select(schema.production_drafts.c.status)).scalar_one() == "editable"


def test_persisted_priced_preview_materializes_one_pinned_attributable_production(
    priced_start_client,
):
    client, db, draft_id, persisted_preview = priced_start_client
    result = start_priced(client, draft_id)

    from engine import profiles, schema
    from engine.states import State

    with db.tx() as conn:
        draft = conn.execute(select(schema.production_drafts)).one()
        topic = conn.execute(select(schema.topics)).one()
        video = conn.execute(select(schema.videos)).one()
        start = conn.execute(select(schema.production_starts)).one()
        review = conn.execute(select(schema.review_events)).one()
        audit = conn.execute(select(schema.audit_events)).one()

    assert result["video_id"] == video.id
    assert draft.status == "started"
    assert topic.batch_id == f"creator:{draft_id}"
    assert video.state == State.TOPIC_APPROVED.value
    assert video.stream_key == "youtube_short"
    assert video.production_brief["core_idea"] == "भारत की पहली रेल का सफर"
    assert video.production_brief["working_title"] == "भारत की पहली रेल"
    assert video.production_brief["references"][0]["may_publish"] is False
    assert video.profile_override == {"prompts": {"target_words": 88}}
    assert video.authorized_cost_cents == 2_000
    assert start.draft_revision == 4
    assert start.cost_preview_id
    assert start.max_authorized_cost_cents == 2_000
    assert start.approval_snapshot == {
        "policy": {"script": "human", "voice": "human", "render": "human"},
        "safeguards_preserved": True,
    }
    assert start.rights_snapshot["references"][0]["intended_use"] == "inspiration_only"
    assert (review.gate, review.action, review.note) == (
        "gate1_topic",
        "approve",
        "creator_start",
    )
    assert audit.kind == "production.started"
    assert "effective_config_id" not in audit.detail

    assert persisted_preview.fingerprint
    pinned = profiles.resolve(video.id)
    assert pinned.raw["prompts"]["temperature"] == 0.41
    assert pinned.raw["prompts"]["target_words"] == 88

    detail = client.get(f"/api/productions/{video.id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "queued_for_writing"
    assert body["destination"]["account_handle"] == "@railstories"
    assert body["incurred_cost_cents"] == 0
    assert body["attention_required"] is False
    serialized = json.dumps(body)
    for internal in ("effective_config_id", "last_error", "ciphertext", "nonce"):
        assert internal not in serialized


def test_verified_start_evidence_wires_creator_item_monthly_and_freshness_limits(
    priced_start_client, monkeypatch
):
    _, db, draft_id, _ = priced_start_client

    from engine import schema
    from engine.briefs.preview import preview_draft
    from engine.briefs.start import StartValidationError
    from engine.briefs.start_context import verify_start_authorization

    with db.tx() as conn:
        conn.execute(schema.projects.update().values(monthly_budget_cents=50))
        conn.execute(schema.channels.update().values(monthly_budget_cents=50))
        monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "50")
        conn.execute(schema.draft_cost_previews.delete())
        preview = preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
        with pytest.raises(StartValidationError) as exc:
            verify_start_authorization(
                conn,
                actor_id="dev-user",
                draft_id=draft_id,
                expected_revision=4,
                operation_key="start-limits",
                maximum_cost_cents=50,
                preview=preview,
            )

    assert {
        "cost.authorization_exceeded",
        "cost.item_limit_exceeded",
        "budget.limit_exceeded",
    } <= {problem.code for problem in exc.value.problems}

    with db.tx() as conn:
        preview = preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
        activate_profile(
            conn,
            scope="project",
            scope_ref="project-1",
            groups={"render": {"music": {"gain_db": -9.0}}},
        )
        with pytest.raises(StartValidationError) as stale:
            verify_start_authorization(
                conn,
                actor_id="dev-user",
                draft_id=draft_id,
                expected_revision=4,
                operation_key="start-stale",
                maximum_cost_cents=2_000,
                preview=preview,
            )
    assert "preview.stale" in {problem.code for problem in stale.value.problems}


# ---------------------------------------------------------------------------
# Release evidence: the committed start spends nothing and leaks nothing
# ---------------------------------------------------------------------------


def test_a_committed_start_calls_no_provider_and_records_no_spend(
    priced_start_client, monkeypatch
):
    """The refusal path already proves this; the path that commits must too."""
    import requests

    from engine import llm as llm_mod
    from engine import schema, storage

    def forbidden(*args, **kwargs):
        raise AssertionError("start must not call a paid provider, storage, or network")

    for name in ("get", "post", "put", "patch", "delete", "request"):
        monkeypatch.setattr(requests, name, forbidden)
    monkeypatch.setattr(requests.Session, "request", forbidden)
    monkeypatch.setattr(llm_mod.AnthropicLLM, "complete", forbidden)
    monkeypatch.setattr(llm_mod, "default", forbidden)
    monkeypatch.setattr(storage, "upload", forbidden)
    monkeypatch.setattr(storage, "download", forbidden)
    monkeypatch.setattr(storage, "presigned_url", forbidden)

    client, db, draft_id, _ = priced_start_client
    result = start_priced(client, draft_id, key="start-spends-nothing")

    with db.tx() as conn:
        assert conn.execute(
            select(func.count()).select_from(schema.cost_events)
        ).scalar_one() == 0
        assert conn.execute(
            select(func.count()).select_from(schema.assets)
        ).scalar_one() == 0
        video = conn.execute(select(schema.videos)).one()

    assert video.id == result["video_id"]
    assert video.effective_config_id is not None


def test_the_start_slice_returns_no_credential_storage_or_provider_internals(
    priced_start_client,
):
    """One sweep over every response the start slice can hand a creator."""
    client, _db, draft_id, _ = priced_start_client
    started = start_priced(client, draft_id, key="start-safety")
    video_id = started["video_id"]

    responses = [
        post_start(client, draft_id, key="start-safety"),
        client.get("/api/draft-starts/start-safety"),
        client.get(f"/api/productions/{video_id}"),
        client.post(
            f"/api/productions/{video_id}/authorization",
            headers={"Idempotency-Key": "safety-authorization"},
            json={"current_maximum_cents": 2_000, "new_maximum_cents": 3_000},
        ),
        client.get("/api/draft-starts/never-issued"),
        client.get("/api/productions/not-a-production"),
    ]

    forbidden = (
        "sealed",
        "nonce",
        "ciphertext",
        "effective_config_id",
        "profile_id",
        "lease_token",
        "Traceback",
        "sqlalchemy",
        "eleven_multilingual",
        "flux-1.1-pro",
        "AnthropicLLM",
        "drafts/draft-rail/references",
    )
    for response in responses:
        assert response.status_code < 500, response.text
        body = response.text
        for needle in forbidden:
            assert needle not in body, f"{needle} leaked from {response.request.url}"
