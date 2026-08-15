from __future__ import annotations

import base64
import json

from sqlalchemy import select

from engine import pipeline, schema
from engine.platforms.youtube import UploadResult
from engine.platforms.youtube_resumable import (
    UploadSessionInterrupted,
)
from engine.states import State
from engine.workers import publishing


def _ready_video(tmp_db, channel, fake_storage, tmp_path):
    from engine.workers import topics as topics_worker

    topics_worker.propose_batch("ch1", n=1)
    render = tmp_path / "render.mp4"
    render.write_bytes(b"rendered-video")
    with tmp_db.tx() as conn:
        video_id = conn.execute(select(schema.videos.c.id)).scalar_one()
        conn.execute(
            schema.script_versions.insert().values(
                video_id=video_id,
                n=1,
                source="ai_draft",
                body="A short script.",
            )
        )
        uri = fake_storage.upload(render, f"videos/{video_id}/render.mp4")
        conn.execute(
            schema.assets.insert().values(
                video_id=video_id,
                kind="render",
                uri=uri,
                provider="ffmpeg",
                bytes=render.stat().st_size,
            )
        )
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(state=State.PUBLISHING.value)
        )
    return video_id


class Client:
    def __init__(self):
        self.starts = 0
        self.probes = 0
        self.resumes = 0
        self.marker_lookups = 0
        self.start_outcomes = []
        self.probe_outcomes = []
        self.marker_outcomes = []

    def verify_identity(self):
        return None

    def start_upload(
        self, path, metadata, marker, on_session, on_progress
    ) -> UploadResult:
        self.starts += 1
        on_session("https://upload.youtube.test/session/secret")
        on_progress(0)
        outcome = self.start_outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def probe_upload(self, session_uri, content_length):
        self.probes += 1
        outcome = self.probe_outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def resume_upload(self, session_uri, path, on_progress):
        self.resumes += 1
        raise AssertionError("resume not expected in this test")

    def find_upload_by_marker(self, marker):
        self.marker_lookups += 1
        outcome = self.marker_outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _install_client(monkeypatch, client):
    key = base64.urlsafe_b64encode(b"p" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    monkeypatch.setattr(
        publishing.YouTubeClient,
        "for_channel",
        lambda channel_id: client,
    )


def test_successful_publish_journals_session_and_attempt(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    video_id = _ready_video(tmp_db, channel, fake_storage, tmp_path)
    client = Client()
    client.start_outcomes = [
        UploadResult("yt-live", "https://youtube.test/shorts/yt-live")
    ]
    _install_client(monkeypatch, client)

    assert pipeline.tick(limit=1, ticker_id="publisher-1") == 1

    with tmp_db.tx() as conn:
        video = conn.execute(
            select(schema.videos).where(schema.videos.c.id == video_id)
        ).one()
        publication = conn.execute(select(schema.publications)).one()
        attempt = conn.execute(select(schema.publication_attempts)).one()
    assert video.state == "published"
    assert publication.state == "live"
    assert publication.platform == "youtube"
    assert attempt.state == "succeeded"
    assert attempt.session_ciphertext is not None
    assert client.starts == 1


def test_lost_final_response_reconciles_existing_video_without_second_start(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    video_id = _ready_video(tmp_db, channel, fake_storage, tmp_path)
    client = Client()
    client.start_outcomes = [UploadSessionInterrupted("youtube.response_lost")]
    _install_client(monkeypatch, client)

    assert pipeline.tick(limit=1, ticker_id="publisher-1") == 0
    with tmp_db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(next_attempt_at=None)
        )
    assert publication.state == "reconciling"

    client.probe_outcomes = [
        UploadResult("yt-existing", "https://youtube.test/shorts/yt-existing")
    ]
    assert pipeline.tick(limit=1, ticker_id="publisher-2") == 1

    with tmp_db.tx() as conn:
        publication = conn.execute(select(schema.publications)).one()
    assert publication.state == "live"
    assert publication.platform_video_id == "yt-existing"
    assert client.starts == 1
    assert client.probes == 1


def test_unresolved_upload_holds_video_without_starting_again(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    video_id = _ready_video(tmp_db, channel, fake_storage, tmp_path)
    client = Client()
    client.start_outcomes = [UploadSessionInterrupted("youtube.response_lost")]
    _install_client(monkeypatch, client)
    assert pipeline.tick(limit=1, ticker_id="publisher-1") == 0
    with tmp_db.tx() as conn:
        conn.execute(
            schema.videos.update()
            .where(schema.videos.c.id == video_id)
            .values(next_attempt_at=None)
        )

    client.probe_outcomes = [
        UploadSessionInterrupted("youtube.session_expired")
    ]
    client.marker_outcomes = [None]
    assert pipeline.tick(limit=1, ticker_id="publisher-2") == 0

    with tmp_db.tx() as conn:
        video = conn.execute(
            select(schema.videos).where(schema.videos.c.id == video_id)
        ).one()
        publication = conn.execute(select(schema.publications)).one()
    assert publication.state == "reconciliation_required"
    assert video.state == "publishing"
    assert video.hold_reason == "publication.reconciliation_required"
    assert video.lease_token is None
    assert client.starts == 1


def test_channel_enabled_platforms_override_niche_platform_defaults(
    tmp_db, channel, fake_llm, fake_storage, tmp_path, monkeypatch
):
    _ready_video(tmp_db, channel, fake_storage, tmp_path)
    client = Client()
    client.start_outcomes = [
        UploadResult("yt-live", "https://youtube.test/shorts/yt-live")
    ]
    _install_client(monkeypatch, client)

    assert pipeline.tick(limit=1, ticker_id="publisher-1") == 1

    with tmp_db.tx() as conn:
        platforms = conn.execute(select(schema.publications.c.platform)).scalars().all()
    assert platforms == ["youtube"]
