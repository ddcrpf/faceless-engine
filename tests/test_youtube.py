from engine.credentials import YouTubeCredential
from engine.platforms.youtube import UploadMetadata, UploadResult, YouTubeClient
from engine.platforms.youtube_resumable import UploadStillInProgress


class Service:
    def __init__(self):
        self.verifications = []

    def mark_verified(self, channel_id, platform, **identity):
        self.verifications.append((channel_id, platform, identity))


class Transport:
    def __init__(self):
        self.calls = []

    def mine_identity(self):
        return {"id": "UC123", "handle": "@channel"}

    def start_upload(
        self, video_path, metadata, operation_marker, on_session, on_progress
    ):
        self.calls.append(("start", video_path, metadata, operation_marker))
        on_session("https://upload.test/session")
        on_progress(4)
        return UploadResult("yt-started", "https://youtube.test/yt-started")

    def probe_upload(self, session_uri, content_length):
        self.calls.append(("probe", session_uri, content_length))
        return UploadStillInProgress(4)

    def resume_upload(self, session_uri, video_path, on_progress):
        self.calls.append(("resume", session_uri, video_path))
        return UploadResult("yt-resumed", "https://youtube.test/yt-resumed")

    def find_upload_by_marker(self, marker):
        self.calls.append(("find", marker))
        return UploadResult("yt-found", "https://youtube.test/yt-found")

    def find_upload_by_id(self, video_id, marker, account_id):
        self.calls.append(("find_id", video_id, marker, account_id))
        return UploadResult(video_id, f"https://youtube.test/{video_id}")


def _client():
    credential = YouTubeCredential(
        client_id="client",
        client_secret="secret",
        refresh_token="refresh",
        project_id="project",
        account_id="UC123",
        account_handle="@channel",
        scopes=("youtube.upload",),
    )
    service = Service()
    transport = Transport()
    return YouTubeClient("ch1", credential, service, transport), transport


def test_client_exposes_resumable_operations_after_identity_verification(tmp_path):
    client, transport = _client()
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    sessions = []
    progress = []

    started = client.start_upload(
        video,
        UploadMetadata("Title", "Description"),
        "faceless-engine-op:operation-1",
        on_session=sessions.append,
        on_progress=progress.append,
    )
    probed = client.probe_upload("https://upload.test/session", 5)
    resumed = client.resume_upload(
        "https://upload.test/session", video, on_progress=progress.append
    )
    found = client.find_upload_by_marker("faceless-engine-op:operation-1")
    supplied = client.find_upload_by_id(
        "yt-supplied", "faceless-engine-op:operation-1"
    )

    assert started.platform_video_id == "yt-started"
    assert probed == UploadStillInProgress(4)
    assert resumed.platform_video_id == "yt-resumed"
    assert found.platform_video_id == "yt-found"
    assert supplied.platform_video_id == "yt-supplied"
    assert sessions == ["https://upload.test/session"]
    assert progress == [4]
    assert [call[0] for call in transport.calls] == [
        "start",
        "probe",
        "resume",
        "find",
        "find_id",
    ]
    assert transport.calls[-1][-1] == "UC123"
