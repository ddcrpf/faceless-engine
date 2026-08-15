from __future__ import annotations

import json

import pytest
import requests

from engine.platforms.youtube import UploadMetadata
from engine.platforms.youtube_resumable import (
    UploadDefinitelyRejected,
    UploadOutcomeUnknown,
    UploadSessionInterrupted,
    UploadStillInProgress,
    YouTubeAuthorizationFailed,
    YouTubeResumableTransport,
)


class FakeResponse:
    def __init__(self, status_code, *, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = dict(headers or {})

    def json(self):
        if self._payload is None:
            raise json.JSONDecodeError("missing", "", 0)
        return self._payload


class FakeSession:
    def __init__(self, *, posts=None, puts=None, gets=None, events=None):
        self.posts = list(posts or [])
        self.puts = list(puts or [])
        self.gets = list(gets or [])
        self.events = events if events is not None else []
        self.calls = []

    def post(self, url, **kwargs):
        self.events.append("post")
        self.calls.append(("post", url, kwargs))
        result = self.posts.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def put(self, url, **kwargs):
        self.events.append("put")
        self.calls.append(("put", url, kwargs))
        result = self.puts.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def get(self, url, **kwargs):
        self.events.append("get")
        self.calls.append(("get", url, kwargs))
        result = self.gets.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _transport(session, *, chunk_size=256 * 1024):
    return YouTubeResumableTransport(
        access_token="access-token",
        session=session,
        chunk_size=chunk_size,
        timeout_seconds=5,
    )


def test_start_reports_session_before_sending_media_and_adds_marker(tmp_path):
    events = []
    session = FakeSession(
        posts=[
            FakeResponse(
                200,
                headers={"Location": "https://upload.youtube.test/session/secret"},
            )
        ],
        puts=[FakeResponse(200, payload={"id": "yt-123"})],
        events=events,
    )
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")

    result = _transport(session).start_upload(
        video,
        UploadMetadata("Title", "Description"),
        "faceless-engine-op:operation-1",
        on_session=lambda uri: events.append("session"),
        on_progress=lambda confirmed: events.append(f"progress:{confirmed}"),
    )

    assert result.platform_video_id == "yt-123"
    assert events.index("session") < events.index("put")
    post = session.calls[0]
    assert post[2]["json"]["snippet"]["tags"] == [
        "faceless-engine-op:operation-1"
    ]
    assert post[2]["headers"]["Authorization"] == "Bearer access-token"


def test_upload_continues_from_provider_confirmed_range(tmp_path):
    chunk = 256 * 1024
    session = FakeSession(
        posts=[
            FakeResponse(200, headers={"Location": "https://upload.test/session"})
        ],
        puts=[
            FakeResponse(308, headers={"Range": f"bytes=0-{chunk - 1}"}),
            FakeResponse(200, payload={"id": "yt-finished"}),
        ],
    )
    video = tmp_path / "video.mp4"
    video.write_bytes(b"a" * (chunk + 7))
    progress = []

    result = _transport(session, chunk_size=chunk).start_upload(
        video,
        UploadMetadata("Title", "Description"),
        "faceless-engine-op:operation-2",
        on_session=lambda uri: None,
        on_progress=progress.append,
    )

    put_calls = [call for call in session.calls if call[0] == "put"]
    assert put_calls[0][2]["headers"]["Content-Range"] == f"bytes 0-{chunk - 1}/{chunk + 7}"
    assert put_calls[1][2]["headers"]["Content-Range"] == f"bytes {chunk}-{chunk + 6}/{chunk + 7}"
    assert progress == [0, chunk]
    assert result.platform_video_id == "yt-finished"


def test_probe_returns_confirmed_bytes_without_creating_new_upload():
    session = FakeSession(
        puts=[FakeResponse(308, headers={"Range": "bytes=0-1048575"})]
    )

    result = _transport(session).probe_upload(
        "https://upload.youtube.test/session/secret", 2_000_000
    )

    assert result == UploadStillInProgress(confirmed_bytes=1_048_576)
    assert session.calls == [
        (
            "put",
            "https://upload.youtube.test/session/secret",
            {
                "headers": {
                    "Authorization": "Bearer access-token",
                    "Content-Length": "0",
                    "Content-Range": "bytes */2000000",
                },
                "data": b"",
                "timeout": 5,
            },
        )
    ]


def test_resume_probes_then_sends_only_remaining_bytes(tmp_path):
    session = FakeSession(
        puts=[
            FakeResponse(308, headers={"Range": "bytes=0-3"}),
            FakeResponse(200, payload={"id": "yt-resumed"}),
        ]
    )
    video = tmp_path / "video.mp4"
    video.write_bytes(b"abcdefgh")

    result = _transport(session).resume_upload(
        "https://upload.youtube.test/session/secret",
        video,
        on_progress=lambda confirmed: None,
    )

    assert session.calls[0][2]["headers"]["Content-Range"] == "bytes */8"
    assert session.calls[1][2]["data"] == b"efgh"
    assert session.calls[1][2]["headers"]["Content-Range"] == "bytes 4-7/8"
    assert result.platform_video_id == "yt-resumed"


@pytest.mark.parametrize("status", [400, 409, 422])
def test_pre_session_rejection_is_definite_and_secret_safe(tmp_path, status):
    session_uri = "https://upload.youtube.test/session/secret"
    session = FakeSession(posts=[FakeResponse(status, payload={"error": session_uri})])
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")

    with pytest.raises(UploadDefinitelyRejected) as captured:
        _transport(session).start_upload(
            video,
            UploadMetadata("Title", "Description"),
            "faceless-engine-op:operation-3",
            on_session=lambda uri: None,
            on_progress=lambda confirmed: None,
        )

    assert captured.value.code == "youtube.definite_rejection"
    assert session_uri not in str(captured.value)


@pytest.mark.parametrize("status", [401, 403])
def test_pre_session_authorization_failure_is_not_a_publication_failure(
    tmp_path, status
):
    session = FakeSession(posts=[FakeResponse(status, payload={"error": "token"})])
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")

    with pytest.raises(YouTubeAuthorizationFailed) as captured:
        _transport(session).start_upload(
            video,
            UploadMetadata("Title", "Description"),
            "faceless-engine-op:operation-auth",
            on_session=lambda uri: None,
            on_progress=lambda confirmed: None,
        )

    assert captured.value.code == "youtube.authorization_failed"


def test_lost_response_after_session_is_interrupted_not_definite(tmp_path):
    session_uri = "https://upload.youtube.test/session/secret"
    session = FakeSession(
        posts=[FakeResponse(200, headers={"Location": session_uri})],
        puts=[requests.ConnectionError(session_uri)],
    )
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")

    with pytest.raises(UploadSessionInterrupted) as captured:
        _transport(session).start_upload(
            video,
            UploadMetadata("Title", "Description"),
            "faceless-engine-op:operation-4",
            on_session=lambda uri: None,
            on_progress=lambda confirmed: None,
        )

    assert captured.value.code == "youtube.response_lost"
    assert session_uri not in str(captured.value)


def test_lost_initiation_response_is_unknown(tmp_path):
    session = FakeSession(posts=[requests.Timeout("provider body and token")])
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")

    with pytest.raises(UploadOutcomeUnknown) as captured:
        _transport(session).start_upload(
            video,
            UploadMetadata("Title", "Description"),
            "faceless-engine-op:operation-5",
            on_session=lambda uri: None,
            on_progress=lambda confirmed: None,
        )

    assert captured.value.code == "youtube.initiation_response_lost"
    assert "token" not in str(captured.value)


def test_find_by_id_requires_exact_account_and_marker():
    marker = "faceless-engine-op:operation-verify"
    session = FakeSession(
        gets=[
            FakeResponse(
                200,
                payload={
                    "items": [
                        {
                            "id": "yt-verified",
                            "snippet": {
                                "channelId": "UC123",
                                "tags": [marker],
                            },
                        }
                    ]
                },
            )
        ]
    )

    result = _transport(session).find_upload_by_id(
        "yt-verified", marker, "UC123"
    )

    assert result.platform_video_id == "yt-verified"


@pytest.mark.parametrize(
    "channel_id,tags",
    [("OTHER", ["faceless-engine-op:operation-verify"]), ("UC123", ["wrong"])],
)
def test_find_by_id_rejects_wrong_account_or_marker(channel_id, tags):
    marker = "faceless-engine-op:operation-verify"
    session = FakeSession(
        gets=[
            FakeResponse(
                200,
                payload={
                    "items": [
                        {
                            "id": "yt-wrong",
                            "snippet": {"channelId": channel_id, "tags": tags},
                        }
                    ]
                },
            )
        ]
    )

    assert _transport(session).find_upload_by_id("yt-wrong", marker, "UC123") is None
