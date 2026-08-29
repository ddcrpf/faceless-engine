from __future__ import annotations

import datetime as dt
import json
import os
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select

from engine import pipeline, schema
from engine.states import State

pytestmark = pytest.mark.postgres


@pytest.fixture()
def postgres_engine(monkeypatch):
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    engine = create_engine(url, pool_pre_ping=True)
    schema.metadata.drop_all(engine)
    schema.metadata.create_all(engine)
    monkeypatch.setattr(pipeline, "is_postgres", lambda: True)
    yield engine
    schema.metadata.drop_all(engine)
    engine.dispose()


def _seed(engine, *, attempts: int = 0) -> str:
    channel_id = f"pg-{uuid4().hex[:8]}"
    topic_id = f"topic-{uuid4().hex[:8]}"
    video_id = f"video-{uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.execute(
            schema.channels.insert().values(
                id=channel_id,
                display_name="Postgres lease test",
                niche_key=f"niche-{uuid4().hex[:8]}",
                platform_accounts={},
                active=True,
            )
        )
        conn.execute(
            schema.topics.insert().values(
                id=topic_id,
                channel_id=channel_id,
                batch_id="test",
                title="Lease test",
                angle="concurrency",
                form_key="test",
            )
        )
        conn.execute(
            schema.videos.insert().values(
                id=video_id,
                channel_id=channel_id,
                topic_id=topic_id,
                state=State.VOICING.value,
                form_key="test",
                attempts=attempts,
            )
        )
    return video_id


def test_two_connections_claim_one_video_once(postgres_engine):
    video_id = _seed(postgres_engine)
    barrier = threading.Barrier(2)
    results: list[list[pipeline.WorkClaim]] = []

    def run(owner: str) -> None:
        with postgres_engine.begin() as conn:
            barrier.wait(timeout=5)
            results.append(pipeline.claim(conn, limit=1, leased_by=owner))

    threads = [threading.Thread(target=run, args=(f"ticker-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert sorted(len(batch) for batch in results) == [0, 1]
    claims = [claim for batch in results for claim in batch]
    assert {claim.video_id for claim in claims} == {video_id}
    with postgres_engine.begin() as conn:
        row = conn.execute(
            select(schema.videos.c.attempts, schema.videos.c.lease_token).where(
                schema.videos.c.id == video_id
            )
        ).one()
    assert row.attempts == 1
    assert row.lease_token == claims[0].lease_token


def test_expired_lease_can_be_taken_over_but_old_owner_is_stale(postgres_engine):
    video_id = _seed(postgres_engine)
    with postgres_engine.begin() as conn:
        first = pipeline.claim(conn, limit=1, leased_by="ticker-a")[0]
    with postgres_engine.begin() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(lease_expires_at=pipeline._now() - dt.timedelta(seconds=1))
        )
    with postgres_engine.begin() as conn:
        second = pipeline.claim(conn, limit=1, leased_by="ticker-b")[0]
    assert second.lease_token != first.lease_token
    with pytest.raises(pipeline.LeaseLost):
        with postgres_engine.begin() as conn:
            pipeline.transition(conn, first, State.VOICE_REVIEW)


def test_active_final_attempt_is_not_swept_until_expiry(postgres_engine):
    video_id = _seed(postgres_engine, attempts=pipeline.MAX_ATTEMPTS - 1)
    with postgres_engine.begin() as conn:
        claim = pipeline.claim(conn, limit=1, leased_by="ticker-a")[0]
    with postgres_engine.begin() as conn:
        assert pipeline.claim(conn, limit=1, leased_by="ticker-b") == []
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.VOICING.value

    with postgres_engine.begin() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(lease_expires_at=pipeline._now() - dt.timedelta(seconds=1))
        )
    with postgres_engine.begin() as conn:
        assert pipeline.claim(conn, limit=1, leased_by="ticker-b") == []
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.FAILED.value
    assert claim.lease_token


def _seed_start_draft(engine) -> str:
    from engine import profiles
    from engine.briefs.preview import preview_draft
    from engine.profiles import store

    now = dt.datetime.now(dt.timezone.utc)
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
    with engine.begin() as conn:
        conn.execute(
            schema.users.insert().values(
                id="pg-user", email="pg-user@example.com", display_name="PG user"
            )
        )
        conn.execute(
            schema.projects.insert().values(
                id="pg-project",
                display_name="PG project",
                platform="youtube",
                timezone="UTC",
                status="active",
                monthly_budget_cents=50_000,
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="pg-member", project_id="pg-project", user_id="pg-user"
            )
        )
        conn.execute(
            schema.project_streams.insert().values(
                id="pg-stream",
                project_id="pg-project",
                key="youtube_short",
                enabled=True,
                settings={},
            )
        )
        conn.execute(
            schema.channels.insert().values(
                id="pg-start-channel",
                display_name="PG channel",
                niche_key="history-animation",
                project_id="pg-project",
                platform_accounts={},
                status="ready",
                active=True,
                monthly_budget_cents=50_000,
            )
        )
        conn.execute(
            schema.channel_credentials.insert().values(
                channel_id="pg-start-channel",
                platform="youtube",
                ciphertext=b"sealed",
                nonce=b"nonce",
                key_version="v1",
                metadata={"account_id": "UC-pg", "account_handle": "@pg"},
                status="connected",
                scopes=["https://www.googleapis.com/auth/youtube.upload"],
                verified_at=now,
            )
        )
        conn.execute(
            schema.project_connections.insert().values(
                id="pg-connection",
                project_id="pg-project",
                platform="youtube",
                external_account_id="UC-pg",
                handle="@pg",
                status="connected",
                capabilities=["https://www.googleapis.com/auth/youtube.upload"],
                metadata={},
                verified_at=now,
            )
        )
        profile_id = store.ensure_profile(
            conn, scope="workspace", scope_ref=schema.WORKSPACE_SCOPE_REF
        )
        version_id = store.create_version(
            conn,
            scope="workspace",
            scope_ref=schema.WORKSPACE_SCOPE_REF,
            groups=groups,
            created_by="pg-user",
        )
        store.activate(conn, profile_id=profile_id, version_id=version_id)
        stream_profile = store.ensure_profile(
            conn,
            scope="stream",
            scope_ref=profiles.stream_scope_ref("pg-project", "youtube_short"),
        )
        stream_version = store.create_version(
            conn,
            scope="stream",
            scope_ref=profiles.stream_scope_ref("pg-project", "youtube_short"),
            groups={"prompts": {"temperature": 0.43}},
            created_by="pg-user",
        )
        store.activate(conn, profile_id=stream_profile, version_id=stream_version)
        conn.execute(
            schema.production_drafts.insert().values(
                id="pg-draft",
                project_id="pg-project",
                created_by_user_id="pg-user",
                revision=2,
                status="editable",
                working_title="PG start",
                stream_key="youtube_short",
                brief={
                    "core_idea": "भारत की पहली रेल",
                    "language_pack": "hindi",
                    "recipe_key": "illustrated_documentary",
                    "script_presentation": "devanagari",
                },
                profile_override={"prompts": {"target_words": 80}},
                approval_override={},
                max_authorized_cost_cents=2_000,
            )
        )
        preview_draft(conn, actor_id="pg-user", draft_id="pg-draft")
    return "pg-draft"


def test_two_postgres_transactions_start_one_draft_once(postgres_engine, monkeypatch):
    from engine.briefs import preview as preview_module
    from engine.briefs.estimate import StageEstimate
    from engine.briefs.start import start_production

    draft_id = _seed_start_draft(postgres_engine)

    def priced_stages(config, brief=None, *, pricing=None):
        return [
            StageEstimate(
                key=key,
                label=label,
                low_cents=5,
                likely_cents=7,
                high_cents=10,
                units=1,
                unit="bounded_units",
                priced=True,
                limits={"enforced": True},
            )
            for key, label in {
                "script": "Writing the script",
                "factcheck": "Checking the facts",
                "voice": "Recording the narration",
                "shot_plan": "Planning the shots",
                "image": "Creating the images",
                "render": "Assembling the video",
            }.items()
        ]

    monkeypatch.setattr(preview_module, "estimate_stage_bounds", priced_stages)
    with postgres_engine.begin() as conn:
        conn.execute(
            schema.draft_cost_previews.delete().where(
                schema.draft_cost_previews.c.draft_id == draft_id
            )
        )
        preview_module.preview_draft(conn, actor_id="pg-user", draft_id=draft_id)

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def run(key) -> None:
        try:
            with postgres_engine.connect() as conn:
                barrier.wait(timeout=5)
                results.append(
                    start_production(
                        conn,
                        actor_id="pg-user",
                        draft_id=draft_id,
                        expected_revision=2,
                        operation_key=key,
                        maximum_cost_cents=2_000,
                    )
                )
        except Exception as exc:  # captured so the main test can report it
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(key,)) for key in ("pg-start-a", "pg-start-b")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert errors == []
    assert len(results) == 2
    assert sum(result.video_id is not None for result in results) >= 1
    reconciled = []
    for key in ("pg-start-a", "pg-start-b"):
        with postgres_engine.connect() as conn:
            reconciled.append(
                start_production(
                    conn,
                    actor_id="pg-user",
                    draft_id=draft_id,
                    expected_revision=2,
                    operation_key=key,
                    maximum_cost_cents=2_000,
                )
            )
    assert len({result.video_id for result in reconciled}) == 1
    with postgres_engine.begin() as conn:
        starts = conn.execute(
            select(schema.production_starts.c.id).where(
                schema.production_starts.c.draft_id == draft_id
            )
        ).all()
        videos = conn.execute(
            select(schema.videos.c.id).where(schema.videos.c.production_draft_id == draft_id)
        ).all()
    assert len(starts) == 1
    assert len(videos) == 1
