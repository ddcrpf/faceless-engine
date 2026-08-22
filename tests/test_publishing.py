"""State and credential-hold tests for publishing workers."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from engine import pipeline, schema
from engine.credentials import CredentialUnavailable
from engine.states import State
from engine.workers import publishing  # noqa: F401


def test_scheduled_advances_to_publishing(tmp_db, channel, fake_llm, fake_storage):
    channel_id, _, _ = channel
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch(channel_id, n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id).limit(1)).scalar_one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="scheduled")
        )

    assert pipeline.tick(limit=1) == 1
    with tmp_db.tx() as conn:
        state = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
    assert state == State.PUBLISHING.value


def _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path) -> str:
    channel_id, _, _ = channel
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch(channel_id, n=1)
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id).limit(1)).scalar_one()
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id,
                n=1,
                source="ai_draft",
                body="A hook. word word.",
                word_count=5,
                est_duration_s=2.0,
            )
        )

    render_path = tmp_path / "render.mp4"
    render_path.write_bytes(b"fake-video-bytes")
    uri = fake_storage.upload(render_path, f"videos/{video_id}/render.mp4")
    with tmp_db.tx() as conn:
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id,
                kind="render",
                uri=uri,
                provider="ffmpeg",
                duration_s=50.0,
                cost_cents=0.0,
            )
        )
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state="publishing")
        )
    return video_id


def test_missing_channel_credential_holds_without_download_or_attempt_loss(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    video_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)
    downloads = []
    monkeypatch.setattr(
        publishing.YouTubeClient,
        "for_channel",
        lambda channel_id: (_ for _ in ()).throw(
            CredentialUnavailable("youtube credential is missing")
        ),
    )
    monkeypatch.setattr(
        publishing.storage,
        "download",
        lambda *args, **kwargs: downloads.append(1),
    )

    assert pipeline.tick(limit=1, ticker_id="publish-1") == 0
    with tmp_db.tx() as conn:
        row = conn.execute(
            select(
                schema.videos.c.attempts,
                schema.videos.c.hold_reason,
                schema.videos.c.lease_token,
            ).where(schema.videos.c.id == video_id)
        ).one()
    assert row.attempts == 0
    assert row.hold_reason == "credential.missing"
    assert row.lease_token is None
    assert downloads == []


def test_registry_rejects_a_platform_with_no_publisher():
    """A platform nobody implemented must fail loudly, naming itself.

    The old code took `platforms[0]` and ran the YouTube path regardless, so an
    Instagram channel would have silently uploaded to YouTube.
    """
    assert "youtube" in publishing.PUBLISHERS

    with pytest.raises(publishing.UnsupportedPlatform, match="tiktok"):
        publishing.resolve_publisher("tiktok")


def test_publish_dispatches_to_the_registered_platform_publisher(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    """The seam: the platform decides the publisher, and no other path runs."""
    video_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)
    published_by = []

    monkeypatch.setitem(
        publishing.PUBLISHERS, "demo", lambda context: published_by.append(context.platform)
    )
    monkeypatch.setattr(
        publishing, "validate_enabled_platforms", lambda cfg, requested: ["demo"]
    )
    monkeypatch.setattr(
        publishing.YouTubeClient,
        "for_channel",
        lambda *args, **kwargs: pytest.fail("the YouTube path must not run for another platform"),
    )

    assert pipeline.tick(limit=1, ticker_id="publish-dispatch") == 1

    assert published_by == ["demo"]
    with tmp_db.tx() as conn:
        row = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == video_id)
        ).scalar_one()
        platform = conn.execute(
            select(schema.publications.c.platform).where(
                schema.publications.c.video_id == video_id
            )
        ).scalar_one()
    assert row == State.PUBLISHED.value
    assert platform == "demo"
