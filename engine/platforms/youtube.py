"""YouTube adapter bound to one registered channel credential."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from engine import spend
from engine.credentials import CredentialService, YouTubeCredential


@dataclass(frozen=True)
class VerifiedYouTubeIdentity:
    account_id: str
    account_handle: str = ""


@dataclass(frozen=True)
class UploadMetadata:
    title: str
    description: str
    category_id: str = "27"
    made_for_kids: bool = False
    ai_disclosure: bool = False


@dataclass(frozen=True)
class UploadResult:
    platform_video_id: str
    url: str


def build_upload_body(metadata: UploadMetadata, *, tags: list[str] | None = None) -> dict:
    """Snippet/status body shared by the simple and resumable upload paths.

    `containsSyntheticMedia` is omitted unless disclosure is explicitly enabled.
    Sending it as false would be an affirmative declaration that the video is not
    synthetic; omitting it declares nothing. Product decision 2026-08-23 is that
    generated video ships without an AI label.
    """
    snippet = {
        "title": metadata.title[:100],
        "description": metadata.description[:5000],
        "categoryId": metadata.category_id,
    }
    if tags:
        snippet["tags"] = tags
    status = {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": metadata.made_for_kids,
    }
    if metadata.ai_disclosure:
        status["containsSyntheticMedia"] = True
    return {"snippet": snippet, "status": status}


class YouTubeIdentityMismatch(RuntimeError):
    pass


class YouTubeCredentialError(RuntimeError):
    pass


class GoogleYouTubeTransport:
    def __init__(self, credential: YouTubeCredential):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        spend.assert_live("youtube")
        credentials = Credentials(
            token=None,
            refresh_token=credential.refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=credential.client_id,
            client_secret=credential.client_secret,
            scopes=list(credential.scopes) or None,
        )
        try:
            credentials.refresh(Request())
            self.youtube = build("youtube", "v3", credentials=credentials)
            from engine.platforms.youtube_resumable import YouTubeResumableTransport

            self.resumable = YouTubeResumableTransport(
                access_token=str(credentials.token),
                chunk_size=int(os.environ.get("YT_UPLOAD_CHUNK_BYTES", str(8 * 1024 * 1024))),
                timeout_seconds=float(os.environ.get("YT_UPLOAD_TIMEOUT_S", "900")),
            )
        except Exception:  # noqa: BLE001 - provider detail may contain request data
            raise YouTubeCredentialError("youtube credential refresh failed") from None

    def mine_identity(self) -> dict:
        try:
            response = self.youtube.channels().list(part="id,snippet", mine=True).execute()
        except Exception:  # noqa: BLE001 - provider detail is intentionally suppressed
            raise YouTubeCredentialError("youtube identity verification failed") from None
        items = response.get("items", [])
        if len(items) != 1:
            raise YouTubeCredentialError("youtube identity verification returned no account")
        item = items[0]
        snippet = item.get("snippet") or {}
        return {
            "id": item.get("id", ""),
            "handle": snippet.get("customUrl", ""),
        }

    def upload(
        self,
        video_path: Path,
        metadata: UploadMetadata,
        on_progress: Callable[[], None] | None = None,
    ) -> dict:
        from googleapiclient.http import MediaFileUpload

        body = build_upload_body(metadata)
        media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
        request = self.youtube.videos().insert(
            part="snippet,status", body=body, media_body=media
        )
        deadline = time.monotonic() + float(os.environ.get("YT_UPLOAD_TIMEOUT_S", "900"))
        response = None
        while response is None:
            if time.monotonic() > deadline:
                raise TimeoutError("youtube upload exceeded configured timeout")
            if on_progress:
                on_progress()
            _, response = request.next_chunk()
        video_id = response["id"]
        return {
            "id": video_id,
            "url": f"https://www.youtube.com/shorts/{video_id}",
        }

    def start_upload(
        self,
        video_path: Path,
        metadata: UploadMetadata,
        operation_marker: str,
        on_session,
        on_progress,
    ) -> UploadResult:
        return self.resumable.start_upload(
            video_path,
            metadata,
            operation_marker,
            on_session,
            on_progress,
        )

    def probe_upload(self, session_uri: str, content_length: int):
        return self.resumable.probe_upload(session_uri, content_length)

    def resume_upload(self, session_uri: str, video_path: Path, on_progress):
        return self.resumable.resume_upload(session_uri, video_path, on_progress)

    def find_upload_by_marker(self, operation_marker: str):
        return self.resumable.find_upload_by_marker(operation_marker)

    def find_upload_by_id(
        self, platform_video_id: str, operation_marker: str, expected_account_id: str
    ):
        return self.resumable.find_upload_by_id(
            platform_video_id, operation_marker, expected_account_id
        )


class YouTubeClient:
    def __init__(
        self,
        channel_id: str,
        credential: YouTubeCredential,
        service: CredentialService,
        transport,
    ):
        self.channel_id = channel_id
        self.credential = credential
        self.service = service
        self.transport = transport
        self._identity: VerifiedYouTubeIdentity | None = None

    @classmethod
    def for_channel(
        cls,
        channel_id: str,
        *,
        service: CredentialService | None = None,
        transport=None,
    ) -> YouTubeClient:
        credential_service = service or CredentialService()
        credential = credential_service.get_youtube(channel_id)
        platform_transport = transport or GoogleYouTubeTransport(credential)
        return cls(channel_id, credential, credential_service, platform_transport)

    def verify_identity(self) -> VerifiedYouTubeIdentity:
        if self._identity is not None:
            return self._identity
        raw = self.transport.mine_identity()
        identity = VerifiedYouTubeIdentity(
            account_id=str(raw.get("id", "")),
            account_handle=str(raw.get("handle", "")),
        )
        if not identity.account_id or identity.account_id != self.credential.account_id:
            raise YouTubeIdentityMismatch(
                "authenticated YouTube account does not match registered account"
            )
        self.service.mark_verified(
            self.channel_id,
            "youtube",
            account_id=identity.account_id,
            account_handle=identity.account_handle,
            scopes=list(self.credential.scopes),
        )
        self._identity = identity
        return identity

    def upload(
        self,
        video_path: Path,
        metadata: UploadMetadata,
        on_progress: Callable[[], None] | None = None,
    ) -> UploadResult:
        self.verify_identity()
        raw = self.transport.upload(video_path, metadata, on_progress=on_progress)
        return UploadResult(platform_video_id=str(raw["id"]), url=str(raw["url"]))

    def start_upload(
        self,
        video_path: Path,
        metadata: UploadMetadata,
        operation_marker: str,
        on_session,
        on_progress,
    ) -> UploadResult:
        self.verify_identity()
        return self.transport.start_upload(
            video_path,
            metadata,
            operation_marker,
            on_session,
            on_progress,
        )

    def probe_upload(self, session_uri: str, content_length: int):
        self.verify_identity()
        return self.transport.probe_upload(session_uri, content_length)

    def resume_upload(self, session_uri: str, video_path: Path, on_progress):
        self.verify_identity()
        return self.transport.resume_upload(session_uri, video_path, on_progress)

    def find_upload_by_marker(self, operation_marker: str):
        self.verify_identity()
        return self.transport.find_upload_by_marker(operation_marker)

    def find_upload_by_id(self, platform_video_id: str, operation_marker: str):
        identity = self.verify_identity()
        return self.transport.find_upload_by_id(
            platform_video_id, operation_marker, identity.account_id
        )
