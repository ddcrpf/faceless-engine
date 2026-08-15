"""Tests for the publishing workers (SCHEDULED + PUBLISHING).

Mocks YouTube and Instagram HTTP calls. Verifies publications rows are written
and state advances to PUBLISHED.
"""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy import select

from engine import pipeline, schema
from engine.states import State
from engine.workers import publishing  # noqa: F401  — registers workers


def _seed_video_at_scheduled(tmp_db, vid_id: str, render_uri: str) -> None:
    with tmp_db.tx() as conn:
        conn.execute(schema.assets.insert().values(
            video_id=vid_id, kind="render", uri=render_uri,
            provider="ffmpeg", duration_s=50.0, cost_cents=0.0,
        ))
        conn.execute(
            schema.videos.update().where(schema.videos.c.id == vid_id)
            .values(state="scheduled")
        )


def test_scheduled_advances_to_publishing(tmp_db, channel, fake_llm, fake_storage):

    ch_id, cfg, _ = channel
    from engine.workers import topics as topics_worker
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()

    with tmp_db.tx() as conn:
        conn.execute(v.update().where(v.c.id == vid_id).values(state="scheduled"))

    n = pipeline.tick(limit=1)
    assert n == 1
    with tmp_db.tx() as conn:
        state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
    assert state == State.PUBLISHING.value


def test_publishing_writes_publication_rows(
    tmp_db, channel, fake_llm, fake_storage, tmp_path
):

    ch_id, cfg, _ = channel
    from engine.workers import topics as topics_worker
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()

    # Seed required rows
    with tmp_db.tx() as conn:
        conn.execute(schema.script_versions.insert().values(
            video_id=vid_id, n=1, source="ai_draft", body="A hook. word word.",
            word_count=5, est_duration_s=2.0,
        ))

    render_path = tmp_path / "render.mp4"
    render_path.write_bytes(b"fake-video-bytes")
    render_uri = fake_storage.upload(render_path, f"videos/{vid_id}/render.mp4")
    _seed_video_at_scheduled(tmp_db, vid_id, render_uri)

    # Set IG user id in platform_accounts
    with tmp_db.tx() as conn:
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == ch_id)
            .values(platform_accounts={"instagram": {"ig_user_id": "12345"}})
        )

    # Skip scheduled state first
    with tmp_db.tx() as conn:
        conn.execute(v.update().where(v.c.id == vid_id).values(state="publishing"))

    yt_url = "https://www.youtube.com/shorts/yt_video_123"
    ig_url = "https://www.instagram.com/reel/xyz"

    yt_rv = ("yt_video_123", yt_url)
    ig_rv = ("ig_media_789", ig_url)
    with (
        patch("engine.workers.publishing._publish_youtube", return_value=yt_rv),
        patch("engine.workers.publishing._publish_instagram", return_value=ig_rv),
    ):
        n = pipeline.tick(limit=1)

    assert n == 1

    with tmp_db.tx() as conn:
        state = conn.execute(select(v.c.state).where(v.c.id == vid_id)).scalar_one()
        pubs = conn.execute(
            select(schema.publications.c.platform, schema.publications.c.platform_video_id)
            .where(schema.publications.c.video_id == vid_id)
        ).fetchall()

    assert state == State.PUBLISHED.value
    platforms = {p.platform for p in pubs}
    assert "youtube" in platforms
    assert "instagram" in platforms
