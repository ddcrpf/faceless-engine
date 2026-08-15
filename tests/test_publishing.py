"""Tests for the publishing workers (SCHEDULED + PUBLISHING).

Mocks YouTube and Instagram HTTP calls. Verifies publications rows are written
and state advances to PUBLISHED.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import select

from engine import pipeline, schema
from engine.credentials import CredentialUnavailable
from engine.states import State
from engine.workers import publishing  # noqa: F401  — registers workers


@pytest.fixture(autouse=True)
def channel_bound_youtube(monkeypatch):
    requested_channel_ids = []

    class Client:
        def verify_identity(self):
            return None

    def for_channel(channel_id):
        requested_channel_ids.append(channel_id)
        return Client()

    monkeypatch.setattr(publishing.YouTubeClient, "for_channel", for_channel, raising=False)
    return requested_channel_ids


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
    tmp_db, channel, fake_llm, fake_storage, tmp_path, channel_bound_youtube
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
    renewed = []
    with (
        patch("engine.workers.publishing._publish_youtube", return_value=yt_rv),
        patch("engine.workers.publishing._publish_instagram", return_value=ig_rv),
        patch(
            "engine.workers.publishing.renew_lease",
            side_effect=lambda conn, claim: renewed.append(claim),
            create=True,
        ),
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
    assert len(renewed) >= 3
    assert len({claim.lease_token for claim in renewed}) == 1
    assert channel_bound_youtube == ["ch1"]


def test_lease_loss_during_youtube_chunk_aborts_before_instagram(
    tmp_db, channel, fake_llm, fake_storage, tmp_path
):
    _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)
    renewals = 0
    instagram_calls = []

    def lose_on_chunk(conn, claim):
        nonlocal renewals
        renewals += 1
        if renewals == 3:
            raise pipeline.LeaseLost("simulated takeover")

    def youtube_calls_progress(*args, **kwargs):
        kwargs["on_progress"]()
        return "never", "never"

    with (
        patch(
            "engine.workers.publishing._publish_youtube",
            side_effect=youtube_calls_progress,
        ),
        patch(
            "engine.workers.publishing._publish_instagram",
            side_effect=lambda *args, **kwargs: instagram_calls.append(1),
        ),
        patch("engine.workers.publishing.renew_lease", side_effect=lose_on_chunk),
    ):
        assert pipeline.tick(limit=1) == 0

    assert renewals == 3
    assert instagram_calls == []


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


# --------------------------------------------------------------------------
# Partial-failure idempotency
# --------------------------------------------------------------------------


def _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path) -> str:
    """A video parked in PUBLISHING with everything it needs to go out."""
    ch_id, _, _ = channel
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(select(v.c.id).limit(1)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid_id, n=1, source="ai_draft", body="A hook. word word.",
            word_count=5, est_duration_s=2.0,
        ))
        conn.execute(
            schema.channels.update().where(schema.channels.c.id == ch_id)
            .values(platform_accounts={"instagram": {"ig_user_id": "12345"}})
        )

    render_path = tmp_path / "render.mp4"
    render_path.write_bytes(b"fake-video-bytes")
    uri = fake_storage.upload(render_path, f"videos/{vid_id}/render.mp4")
    with tmp_db.tx() as conn:
        conn.execute(schema.assets.insert().values(
            video_id=vid_id, kind="render", uri=uri,
            provider="ffmpeg", duration_s=50.0, cost_cents=0.0,
        ))
        conn.execute(v.update().where(v.c.id == vid_id).values(state="publishing"))
    return vid_id


def _pubs(tmp_db, vid_id: str) -> dict[str, tuple[str, object]]:
    p = schema.publications
    with tmp_db.tx() as conn:
        rows = conn.execute(
            select(p.c.platform, p.c.state, p.c.published_at).where(p.c.video_id == vid_id)
        ).all()
    return {r.platform: (r.state, r.published_at) for r in rows}


def test_instagram_failure_does_not_reupload_youtube_on_retry(
    tmp_db, channel, fake_llm, fake_storage, tmp_path
):
    """The worst bug in the system: one IG hiccup produced duplicate public videos.

    Platforms published serially with the PUBLISHED transition after the loop,
    so an IG failure re-ran the whole worker -- re-uploading to YouTube (1600
    quota units, a second public video), then dying on uq_pub_platform. Up to
    four duplicates from one transient error.
    """
    vid_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)

    yt_calls, ig_calls = [], []

    def fake_yt(*a, **kw):
        yt_calls.append(1)
        return ("yt_video_123", "https://www.youtube.com/shorts/yt_video_123")

    def flaky_ig(*a, **kw):
        ig_calls.append(1)
        raise RuntimeError("Instagram media processing failed")

    # Attempt 1: YouTube succeeds, Instagram fails.
    with (
        patch("engine.workers.publishing._publish_youtube", side_effect=fake_yt),
        patch("engine.workers.publishing._publish_instagram", side_effect=flaky_ig),
    ):
        pipeline.tick(limit=1)

    assert yt_calls == [1], "YouTube should have been uploaded once"
    state = _pubs(tmp_db, vid_id)
    assert state["youtube"][0] == "live"
    assert state["youtube"][1] is not None, "published_at must be written"
    assert state["instagram"][0] == "failed"

    with tmp_db.tx() as conn:
        vstate = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == vid_id)
        ).scalar_one()
    assert vstate == State.PUBLISHING.value, "must stay put so the retry happens"

    # Attempt 2: Instagram recovers.
    with tmp_db.tx() as conn:
        conn.execute(schema.videos.update().values(next_attempt_at=None))

    def good_ig(*a, **kw):
        ig_calls.append(1)
        return ("ig_media_789", "https://www.instagram.com/reel/xyz")

    with (
        patch("engine.workers.publishing._publish_youtube", side_effect=fake_yt),
        patch("engine.workers.publishing._publish_instagram", side_effect=good_ig),
    ):
        pipeline.tick(limit=1)

    assert yt_calls == [1], "YouTube must NOT be re-uploaded -- that is the bug"
    assert len(ig_calls) == 2, "only Instagram should be retried"

    final = _pubs(tmp_db, vid_id)
    assert final["youtube"][0] == "live"
    assert final["instagram"][0] == "live"
    assert final["instagram"][1] is not None

    with tmp_db.tx() as conn:
        vstate = conn.execute(
            select(schema.videos.c.state).where(schema.videos.c.id == vid_id)
        ).scalar_one()
    assert vstate == State.PUBLISHED.value


def test_one_row_per_platform_survives_repeated_attempts(
    tmp_db, channel, fake_llm, fake_storage, tmp_path
):
    """uq_pub_platform must never be violated, however many retries happen."""
    vid_id = _video_ready_to_publish(tmp_db, channel, fake_storage, tmp_path)

    def boom(*a, **kw):
        raise RuntimeError("down")

    for _ in range(3):
        with (
            patch("engine.workers.publishing._publish_youtube", side_effect=boom),
            patch("engine.workers.publishing._publish_instagram", side_effect=boom),
        ):
            pipeline.tick(limit=1)
        with tmp_db.tx() as conn:
            conn.execute(schema.videos.update().values(next_attempt_at=None))

    rows = _pubs(tmp_db, vid_id)
    assert sorted(rows) == ["instagram", "youtube"], "exactly one row per platform"
    assert all(state == "failed" for state, _ in rows.values())


def test_ig_caption_hashtags_come_from_niche_config():
    """The worker hardcoded #history, so the science channel would mis-tag."""
    from engine.workers.publishing import _build_ig_caption

    caption = _build_ig_caption("T", "A", ["science", "space"])
    assert "#science #space" in caption
    assert "#history" not in caption

    assert _build_ig_caption("T", "A", []) == "T\n\nA"
