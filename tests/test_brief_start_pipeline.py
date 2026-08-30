from __future__ import annotations

from sqlalchemy import func, select

from tests.brief_start_helpers import (
    activate_profile,
    post_start,
    start_priced,
)

pytest_plugins = ("tests.brief_start_fixtures",)


def test_started_production_keeps_stream_and_item_pin_after_live_profile_edit(
    priced_start_client,
):
    client, db, draft_id, _ = priced_start_client
    started = start_priced(client, draft_id)

    from engine import profiles, schema

    before = profiles.resolve(started["video_id"]).raw
    with db.tx() as conn:
        activate_profile(
            conn,
            scope="project",
            scope_ref="project-1",
            groups={"prompts": {"target_words": 25, "temperature": 0.9}},
        )
    assert profiles.resolve(started["video_id"]).raw == before

    with db.tx() as conn:
        config_id = conn.execute(
            select(schema.videos.c.effective_config_id).where(
                schema.videos.c.id == started["video_id"]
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


def test_tick_enters_registered_scripting_worker_after_start_commit(
    priced_start_client, fake_llm
):
    client, db, draft_id, _ = priced_start_client
    started = start_priced(client, draft_id)

    from engine import pipeline, schema
    from engine.states import State
    from engine.workers import script as script_worker  # noqa: F401

    assert fake_llm.calls == []
    assert client.get("/api/gate/1").json() == []
    assert pipeline.tick(limit=1, ticker_id="start-test") == 1
    assert fake_llm.calls == []
    with db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == started["video_id"])
        ).scalar_one()
    assert state == State.SCRIPTING.value

    assert pipeline.tick(limit=1, ticker_id="script-test") == 1
    with db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == started["video_id"])
        ).scalar_one()
        scripts = conn.execute(
            select(func.count())
            .select_from(schema.script_versions)
            .where(schema.script_versions.c.video_id == started["video_id"])
        ).scalar_one()
        gate1_rows = conn.execute(
            select(func.count())
            .select_from(schema.review_events)
            .where(
                schema.review_events.c.video_id == started["video_id"],
                schema.review_events.c.gate == "gate1_topic",
            )
        ).scalar_one()
    assert state == State.FACT_CHECKING.value
    assert scripts == 1
    assert gate1_rows == 1
    assert fake_llm.calls


def test_start_outcome_and_production_detail_are_membership_scoped(priced_start_client):
    client, _, draft_id, _ = priced_start_client
    started = start_priced(client, draft_id, key="start-private")

    from api.app import app
    from api.auth import require_current_user
    from engine.authentication import CurrentUser

    app.dependency_overrides[require_current_user] = lambda: CurrentUser(
        id="outsider", email="outsider@example.com", display_name="Outsider"
    )
    try:
        assert client.get("/api/draft-starts/start-private").status_code == 404
        assert client.get(f"/api/productions/{started['video_id']}").status_code == 404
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
        assert post_start(client, draft_id, key="outsider-start").status_code == 404
        assert client.get("/api/draft-starts/outsider-start").status_code == 404
    finally:
        app.dependency_overrides.clear()
