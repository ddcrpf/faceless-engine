from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path

import pytest
from sqlalchemy import select

from engine import schema

pytestmark = pytest.mark.postgres
pytest_plugins = ("tests.postgres_fixtures",)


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
    from engine.briefs.start import StartConflict, start_production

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
    conflicts = []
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
        except StartConflict:
            conflicts.append(key)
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
    assert len(results) + len(conflicts) == 2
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
