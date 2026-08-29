from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import func, select


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _activate_profile(conn, *, scope: str, scope_ref: str, groups: dict) -> int:
    from engine.profiles import store

    version_id = store.create_version(
        conn,
        scope=scope,
        scope_ref=scope_ref,
        groups=groups,
        created_by="dev-user",
    )
    profile_id = store.ensure_profile(conn, scope=scope, scope_ref=scope_ref)
    store.activate(conn, profile_id=profile_id, version_id=version_id)
    return version_id


def _workspace_groups() -> dict:
    fixture = Path(__file__).parent / "fixtures" / "history_animation_golden.json"
    groups = json.loads(fixture.read_text(encoding="utf-8"))
    groups["production"] = {
        "language_pack": "hindi",
        "register": "conversational",
        "script_presentation": "devanagari",
        "recipe_key": "illustrated_documentary",
        "target_duration_s": 45,
        "hook_enabled": True,
    }
    return groups


def _seed_startable_draft(conn, *, project_id: str = "project-1") -> str:
    from engine import profiles, schema
    from engine.briefs.preview import preview_draft

    conn.execute(
        schema.projects.insert().values(
            id=project_id,
            display_name="Rail stories",
            platform="youtube",
            timezone="UTC",
            status="active",
            monthly_budget_cents=50_000,
        )
    )
    conn.execute(
        schema.project_members.insert().values(
            id=f"member-{project_id}", project_id=project_id, user_id="dev-user"
        )
    )
    conn.execute(
        schema.project_streams.insert().values(
            id=f"stream-{project_id}",
            project_id=project_id,
            key="youtube_short",
            enabled=True,
            settings={},
        )
    )
    conn.execute(
        schema.channels.insert().values(
            id=f"channel-{project_id}",
            display_name="Rail stories",
            niche_key="history-animation",
            project_id=project_id,
            platform_accounts={},
            status="ready",
            active=True,
            monthly_budget_cents=50_000,
        )
    )
    verified_at = _now()
    conn.execute(
        schema.channel_credentials.insert().values(
            channel_id=f"channel-{project_id}",
            platform="youtube",
            ciphertext=b"sealed",
            nonce=b"nonce",
            key_version="v1",
            metadata={"account_id": "UC-rail", "account_handle": "@railstories"},
            status="connected",
            scopes=["upload"],
            verified_at=verified_at,
        )
    )
    conn.execute(
        schema.project_connections.insert().values(
            id=f"connection-{project_id}",
            project_id=project_id,
            platform="youtube",
            external_account_id="UC-rail",
            handle="@railstories",
            status="connected",
            capabilities=["upload"],
            metadata={},
            verified_at=verified_at,
        )
    )
    _activate_profile(
        conn,
        scope="workspace",
        scope_ref=schema.WORKSPACE_SCOPE_REF,
        groups=_workspace_groups(),
    )
    _activate_profile(
        conn,
        scope="stream",
        scope_ref=profiles.stream_scope_ref(project_id, "youtube_short"),
        groups={"prompts": {"temperature": 0.41}},
    )
    draft_id = "draft-rail"
    conn.execute(
        schema.production_drafts.insert().values(
            id=draft_id,
            project_id=project_id,
            created_by_user_id="dev-user",
            revision=4,
            status="editable",
            working_title="भारत की पहली रेल",
            stream_key="youtube_short",
            brief={
                "core_idea": "भारत की पहली रेल का सफर",
                "audience_outcome": "दर्शक समझें कि पहली यात्रा कैसी थी",
                "angle": "यात्रियों की नज़र से",
                "language_pack": "hindi",
                "recipe_key": "illustrated_documentary",
                "script_presentation": "devanagari",
            },
            profile_override={"prompts": {"target_words": 88}},
            approval_override={"script": "human"},
            max_authorized_cost_cents=2_000,
        )
    )
    conn.execute(
        schema.production_draft_references.insert().values(
            id="reference-inspiration",
            draft_id=draft_id,
            source_kind="description",
            source_value="Use the pacing, not the protected expression",
            intended_use="inspiration_only",
            rights_status="creator_declared",
        )
    )
    preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
    return draft_id


@pytest.fixture()
def start_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'start.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from fastapi.testclient import TestClient

    from engine import db, schema

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.users.insert().values(
                id="dev-user", email="dev@localhost", display_name="Developer"
            )
        )
        draft_id = _seed_startable_draft(conn)

    from api.app import app

    with TestClient(app) as client:
        yield client, db, draft_id
    db.reset_engine()


def _post_start(client, draft_id: str, *, key: str, maximum: int = 2_000):
    return client.post(
        f"/api/drafts/{draft_id}/start",
        headers={"Idempotency-Key": key},
        json={"expected_revision": 4, "maximum_cost_cents": maximum},
    )


def _synthetic_authorization(conn, *, draft_id: str, key: str, maximum: int = 2_000):
    """Replace only Task 5's unpriced verdict; every other fact stays real."""
    from engine.briefs.preview import preview_draft
    from engine.briefs.start_context import verify_start_authorization

    preview = preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
    synthetic = replace(preview, unpriced_stages=[], problems=[])
    return verify_start_authorization(
        conn,
        actor_id="dev-user",
        draft_id=draft_id,
        expected_revision=4,
        operation_key=key,
        maximum_cost_cents=maximum,
        preview=synthetic,
    )


def _materialize(db, draft_id: str, *, key: str = "start-synthetic"):
    from engine.briefs.start_materialize import materialize_authorized_start

    with db.tx() as conn:
        authorization = _synthetic_authorization(conn, draft_id=draft_id, key=key)
        return materialize_authorized_start(conn, authorization)


def test_public_start_refuses_current_unpriced_paid_stages_and_preserves_draft(
    start_client, monkeypatch
):
    client, db, draft_id = start_client

    def forbidden(*args, **kwargs):
        raise AssertionError("start must not call a provider")

    monkeypatch.setattr("engine.llm.AnthropicLLM.complete", forbidden)
    response = _post_start(client, draft_id, key="start-public")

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
        assert conn.execute(select(func.count()).select_from(schema.cost_events)).scalar_one() == 0


def test_public_start_revalidates_all_mutable_safeguards_in_its_transaction(start_client):
    client, db, draft_id = start_client

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.projects.update()
            .where(schema.projects.c.id == "project-1")
            .values(status="paused")
        )
        conn.execute(
            schema.channels.update()
            .where(schema.channels.c.id == "channel-project-1")
            .values(status="paused")
        )
        conn.execute(
            schema.project_streams.update()
            .where(schema.project_streams.c.project_id == "project-1")
            .values(enabled=False)
        )
        conn.execute(
            schema.channel_credentials.update()
            .where(schema.channel_credentials.c.channel_id == "channel-project-1")
            .values(expires_at=_now() - dt.timedelta(minutes=1))
        )
        conn.execute(
            schema.project_connections.update()
            .where(schema.project_connections.c.project_id == "project-1")
            .values(external_account_id="different-account")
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

    response = _post_start(client, draft_id, key="start-revalidate")
    assert response.status_code == 422
    codes = {problem["code"] for problem in response.json()["detail"]["problems"]}
    assert {
        "project.inactive",
        "destination.stream_disabled",
        "destination.account_project_mismatch",
        "destination.account_expired",
        "references.rights_review_required",
        "approval.safeguards_required",
        "budget.start_unavailable",
        "production.channel_unavailable",
        "cost.unpriced_stage",
    } <= codes
    with db.tx() as conn:
        assert (
            conn.execute(
                select(schema.production_drafts.c.status).where(
                    schema.production_drafts.c.id == draft_id
                )
            ).scalar_one()
            == "editable"
        )


def test_synthetic_authorization_materializes_one_pinned_attributable_production(start_client):
    client, db, draft_id = start_client
    result = _materialize(db, draft_id)

    from engine import profiles, schema
    from engine.states import State

    with db.tx() as conn:
        draft = conn.execute(
            select(schema.production_drafts).where(schema.production_drafts.c.id == draft_id)
        ).one()
        topic = conn.execute(select(schema.topics)).one()
        video = conn.execute(select(schema.videos)).one()
        start = conn.execute(select(schema.production_starts)).one()
        review = conn.execute(select(schema.review_events)).one()
        audit = conn.execute(select(schema.audit_events)).one()

    assert result.video_id == video.id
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
    assert start.approval_snapshot == {
        "policy": {"script": "human"},
        "safeguards_preserved": True,
    }
    assert start.rights_snapshot["references"][0]["intended_use"] == "inspiration_only"
    assert review.gate == "gate1_topic"
    assert review.action == "approve"
    assert review.note == "creator_start"
    assert audit.kind == "production.started"
    assert "effective_config_id" not in audit.detail

    pinned = profiles.resolve(video.id)
    assert pinned.raw["prompts"]["temperature"] == 0.41
    assert pinned.raw["prompts"]["target_words"] == 88

    detail = client.get(f"/api/productions/{video.id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["video_id"] == video.id
    assert body["status"] == "queued_for_writing"
    assert body["destination"]["account_handle"] == "@railstories"
    assert body["incurred_cost_cents"] == 0
    assert body["attention_required"] is False
    serialized = json.dumps(body)
    for internal in ("effective_config_id", "last_error", "ciphertext", "nonce"):
        assert internal not in serialized


def test_verified_start_evidence_wires_creator_item_monthly_and_freshness_limits(start_client):
    _, db, draft_id = start_client

    from engine import schema
    from engine.briefs.preview import preview_draft
    from engine.briefs.start import StartValidationError
    from engine.briefs.start_context import verify_start_authorization

    with db.tx() as conn:
        conn.execute(
            schema.projects.update()
            .where(schema.projects.c.id == "project-1")
            .values(monthly_budget_cents=850)
        )
        conn.execute(
            schema.channels.update()
            .where(schema.channels.c.id == "channel-project-1")
            .values(monthly_budget_cents=850)
        )
        preview = preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
        bounded = replace(
            preview,
            low_cents=900,
            likely_cents=900,
            high_cents=900,
            unpriced_stages=[],
            problems=[],
        )
        with pytest.raises(StartValidationError) as exc:
            verify_start_authorization(
                conn,
                actor_id="dev-user",
                draft_id=draft_id,
                expected_revision=4,
                operation_key="start-limits",
                maximum_cost_cents=700,
                preview=bounded,
            )

    assert {
        "cost.authorization_exceeded",
        "cost.item_limit_exceeded",
        "budget.limit_exceeded",
    } <= {problem.code for problem in exc.value.problems}

    with db.tx() as conn:
        preview = preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
        _activate_profile(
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
                preview=replace(preview, unpriced_stages=[], problems=[]),
            )
    assert "preview.stale" in {problem.code for problem in stale.value.problems}


def test_same_key_replays_different_body_conflicts_and_later_key_returns_existing(start_client):
    _, db, draft_id = start_client
    first = _materialize(db, draft_id, key="start-one")

    from engine.briefs.start import StartConflict, start_production

    with db.tx() as conn:
        replay = start_production(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            expected_revision=4,
            operation_key="start-one",
            maximum_cost_cents=2_000,
        )
        with pytest.raises(StartConflict):
            start_production(
                conn,
                actor_id="dev-user",
                draft_id=draft_id,
                expected_revision=4,
                operation_key="start-one",
                maximum_cost_cents=2_001,
            )
        second = start_production(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            expected_revision=4,
            operation_key="start-two",
            maximum_cost_cents=2_000,
        )
        from engine import schema

        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 1
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 1
        )

    assert replay.video_id == first.video_id == second.video_id


def test_uncertain_operation_reconciles_to_committed_start(start_client):
    client, db, draft_id = start_client
    started = _materialize(db, draft_id, key="start-uncertain")

    from engine import schema

    with db.tx() as conn:
        conn.execute(
            schema.draft_operations.update()
            .where(schema.draft_operations.c.operation_key == "start-uncertain")
            .values(state="uncertain", result=None)
        )

    response = client.get("/api/draft-starts/start-uncertain")
    assert response.status_code == 200
    assert response.json()["video_id"] == started.video_id
    with db.tx() as conn:
        operation = conn.execute(
            select(schema.draft_operations).where(
                schema.draft_operations.c.operation_key == "start-uncertain"
            )
        ).one()
    assert operation.state == "committed"


def test_different_key_waits_behind_an_unresolved_start_outcome(start_client):
    _, db, draft_id = start_client

    from engine import schema
    from engine.briefs.operations import canonical_operation_hash
    from engine.briefs.start import start_production

    with db.tx() as conn:
        conn.execute(
            schema.draft_operations.insert().values(
                id="uncertain-operation",
                actor_user_id="dev-user",
                project_id="project-1",
                operation_key="lost-response",
                kind="start",
                request_hash=canonical_operation_hash(
                    actor_id="dev-user",
                    project_id="project-1",
                    kind="start",
                    draft_id=draft_id,
                    expected_revision=4,
                    body={"maximum_cost_cents": 2_000},
                ),
                state="uncertain",
                draft_id=draft_id,
                result=None,
            )
        )
        outcome = start_production(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            expected_revision=4,
            operation_key="different-key",
            maximum_cost_cents=2_000,
        )
        assert conn.execute(select(func.count()).select_from(schema.videos)).scalar_one() == 0
        assert (
            conn.execute(select(func.count()).select_from(schema.production_starts)).scalar_one()
            == 0
        )

    assert outcome.outcome == "checking_outcome"
    assert outcome.video_id is None


def test_started_production_keeps_stream_and_item_pin_after_live_profile_edit(start_client):
    _, db, draft_id = start_client
    started = _materialize(db, draft_id)

    from engine import profiles, schema

    before = profiles.resolve(started.video_id).raw
    with db.tx() as conn:
        _activate_profile(
            conn,
            scope="project",
            scope_ref="project-1",
            groups={"prompts": {"target_words": 25, "temperature": 0.9}},
        )
    assert profiles.resolve(started.video_id).raw == before

    with db.tx() as conn:
        config_id = conn.execute(
            select(schema.videos.c.effective_config_id).where(
                schema.videos.c.id == started.video_id
            )
        ).scalar_one()
    assert config_id is not None


def test_unpinned_video_resolution_includes_its_stream_before_item_override(start_client):
    _, db, _ = start_client

    from engine import profiles, schema
    from engine.states import State

    with db.tx() as conn:
        conn.execute(
            schema.topics.insert().values(
                id="topic-live-resolution",
                channel_id="channel-project-1",
                batch_id="legacy",
                title="Live fallback",
                angle="Profile resolution",
                form_key="object_as_lens",
            )
        )
        conn.execute(
            schema.videos.insert().values(
                id="video-live-resolution",
                channel_id="channel-project-1",
                topic_id="topic-live-resolution",
                state=State.TOPIC_APPROVED.value,
                form_key="object_as_lens",
                stream_key="youtube_short",
                profile_override={"prompts": {"target_words": 66}},
            )
        )

    resolved = profiles.resolve("video-live-resolution")
    assert resolved.raw["prompts"]["temperature"] == 0.41
    assert resolved.raw["prompts"]["target_words"] == 66


def test_tick_enters_registered_scripting_worker_after_start_commit(start_client, fake_llm):
    client, db, draft_id = start_client
    started = _materialize(db, draft_id)

    from engine import pipeline, schema
    from engine.states import State
    from engine.workers import script as script_worker  # noqa: F401

    assert fake_llm.calls == []
    assert client.get("/api/gate/1").json() == []
    assert pipeline.tick(limit=1, ticker_id="start-test") == 1
    assert fake_llm.calls == []
    with db.tx() as conn:
        assert (
            conn.execute(
                select(schema.videos.c.state).where(schema.videos.c.id == started.video_id)
            ).scalar_one()
            == State.SCRIPTING.value
        )

    assert pipeline.tick(limit=1, ticker_id="script-test") == 1
    with db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == started.video_id)
        ).scalar_one()
        scripts = conn.execute(
            select(func.count())
            .select_from(schema.script_versions)
            .where(schema.script_versions.c.video_id == started.video_id)
        ).scalar_one()
        gate1_rows = conn.execute(
            select(func.count())
            .select_from(schema.review_events)
            .where(
                schema.review_events.c.video_id == started.video_id,
                schema.review_events.c.gate == "gate1_topic",
            )
        ).scalar_one()
    assert state == State.FACT_CHECKING.value
    assert scripts == 1
    assert gate1_rows == 1
    assert fake_llm.calls


def test_start_outcome_and_production_detail_are_membership_scoped(start_client):
    client, db, draft_id = start_client
    started = _materialize(db, draft_id, key="start-private")

    from api.app import app
    from api.auth import require_current_user
    from engine.authentication import CurrentUser

    app.dependency_overrides[require_current_user] = lambda: CurrentUser(
        id="outsider", email="outsider@example.com", display_name="Outsider"
    )
    try:
        assert client.get("/api/draft-starts/start-private").status_code == 404
        assert client.get(f"/api/productions/{started.video_id}").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_non_member_cannot_start_or_discover_another_projects_draft(start_client):
    client, _, draft_id = start_client

    from api.app import app
    from api.auth import require_current_user
    from engine.authentication import CurrentUser

    app.dependency_overrides[require_current_user] = lambda: CurrentUser(
        id="outsider", email="outsider@example.com", display_name="Outsider"
    )
    try:
        assert _post_start(client, draft_id, key="outsider-start").status_code == 404
        assert client.get("/api/draft-starts/outsider-start").status_code == 404
    finally:
        app.dependency_overrides.clear()
