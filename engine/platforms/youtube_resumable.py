"""Observable implementation of YouTube's resumable-upload protocol."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import requests

from engine.platforms.youtube import UploadMetadata, UploadResult

_UPLOADS_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
_PLAYLIST_ITEMS_URL = "https://www.googleapis.com/youtube/v3/playlistItems"
_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
_RANGE = re.compile(r"^bytes=0-(\d+)$")


class YouTubeUploadError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class UploadDefinitelyRejected(YouTubeUploadError):
    pass


class UploadSessionInterrupted(YouTubeUploadError):
    pass


class UploadOutcomeUnknown(YouTubeUploadError):
    pass


class YouTubeAuthorizationFailed(YouTubeUploadError):
    pass


@dataclass(frozen=True)
class UploadStillInProgress:
    confirmed_bytes: int


class YouTubeResumableTransport:
    def __init__(
        self,
        *,
        access_token: str,
        session=None,
        chunk_size: int = 8 * 1024 * 1024,
        timeout_seconds: float = 30,
        max_lookup_pages: int = 4,
    ):
        if chunk_size <= 0:
            raise ValueError("chunk size must be positive")
        self._token = access_token
        self._session = session or requests.Session()
        self._chunk_size = chunk_size
        self._timeout = timeout_seconds
        self._max_lookup_pages = max_lookup_pages

    def _authorization(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    @staticmethod
    def _result(response) -> UploadResult:
        try:
            video_id = response.json()["id"]
        except (KeyError, TypeError, ValueError):
            raise UploadOutcomeUnknown("youtube.malformed_response") from None
        if not isinstance(video_id, str) or not video_id:
            raise UploadOutcomeUnknown("youtube.malformed_response")
        return UploadResult(
            platform_video_id=video_id,
            url=f"https://www.youtube.com/shorts/{video_id}",
        )

    @staticmethod
    def _confirmed_bytes(response) -> int:
        value = response.headers.get("Range", "")
        matched = _RANGE.fullmatch(value)
        return int(matched.group(1)) + 1 if matched else 0

    def start_upload(
        self,
        video_path: Path,
        metadata: UploadMetadata,
        operation_marker: str,
        on_session,
        on_progress,
    ) -> UploadResult:
        content_length = video_path.stat().st_size
        headers = self._authorization() | {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(content_length),
            "X-Upload-Content-Type": "video/mp4",
        }
        body = {
            "snippet": {
                "title": metadata.title[:100],
                "description": metadata.description[:5000],
                "categoryId": metadata.category_id,
                "tags": [operation_marker],
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": metadata.made_for_kids,
                "containsSyntheticMedia": metadata.ai_disclosure,
            },
        }
        try:
            response = self._session.post(
                _UPLOADS_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers=headers,
                json=body,
                timeout=self._timeout,
            )
        except requests.RequestException:
            raise UploadOutcomeUnknown("youtube.initiation_response_lost") from None
        if response.status_code in (401, 403):
            raise YouTubeAuthorizationFailed("youtube.authorization_failed")
        if 400 <= response.status_code < 500:
            raise UploadDefinitelyRejected("youtube.definite_rejection")
        if response.status_code >= 500:
            raise UploadOutcomeUnknown("youtube.initiation_response_lost")
        session_uri = response.headers.get("Location")
        if not session_uri:
            raise UploadOutcomeUnknown("youtube.missing_session_uri")
        on_session(session_uri)
        return self._send_from(
            session_uri, video_path, 0, content_length, on_progress
        )

    def probe_upload(
        self, session_uri: str, content_length: int
    ) -> UploadResult | UploadStillInProgress:
        headers = self._authorization() | {
            "Content-Length": "0",
            "Content-Range": f"bytes */{content_length}",
        }
        try:
            response = self._session.put(
                session_uri,
                headers=headers,
                data=b"",
                timeout=self._timeout,
            )
        except requests.RequestException:
            raise UploadSessionInterrupted("youtube.response_lost") from None
        if response.status_code in (200, 201):
            return self._result(response)
        if response.status_code == 308:
            return UploadStillInProgress(self._confirmed_bytes(response))
        if response.status_code in (404, 410):
            raise UploadSessionInterrupted("youtube.session_expired")
        if response.status_code >= 500:
            raise UploadSessionInterrupted("youtube.session_interrupted")
        raise UploadOutcomeUnknown("youtube.probe_rejected")

    def resume_upload(
        self, session_uri: str, video_path: Path, on_progress
    ) -> UploadResult | UploadStillInProgress:
        content_length = video_path.stat().st_size
        status = self.probe_upload(session_uri, content_length)
        if isinstance(status, UploadResult):
            return status
        if status.confirmed_bytes >= content_length:
            return status
        return self._send_from(
            session_uri,
            video_path,
            status.confirmed_bytes,
            content_length,
            on_progress,
        )

    def _send_from(
        self,
        session_uri: str,
        video_path: Path,
        offset: int,
        content_length: int,
        on_progress,
    ) -> UploadResult:
        with video_path.open("rb") as media:
            media.seek(offset)
            while offset < content_length:
                on_progress(offset)
                data = media.read(min(self._chunk_size, content_length - offset))
                end = offset + len(data) - 1
                headers = self._authorization() | {
                    "Content-Length": str(len(data)),
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes {offset}-{end}/{content_length}",
                }
                try:
                    response = self._session.put(
                        session_uri,
                        headers=headers,
                        data=data,
                        timeout=self._timeout,
                    )
                except requests.RequestException:
                    raise UploadSessionInterrupted("youtube.response_lost") from None
                if response.status_code in (200, 201):
                    return self._result(response)
                if response.status_code == 308:
                    confirmed = self._confirmed_bytes(response)
                    if confirmed <= offset:
                        raise UploadSessionInterrupted("youtube.invalid_confirmed_range")
                    offset = confirmed
                    media.seek(offset)
                    continue
                if response.status_code in (404, 410):
                    raise UploadSessionInterrupted("youtube.session_expired")
                if response.status_code >= 500:
                    raise UploadSessionInterrupted("youtube.session_interrupted")
                raise UploadOutcomeUnknown("youtube.chunk_rejected")
        raise UploadOutcomeUnknown("youtube.incomplete_without_response")

    def _get_json(self, url: str, params: dict) -> dict:
        try:
            response = self._session.get(
                url,
                params=params,
                headers=self._authorization(),
                timeout=self._timeout,
            )
        except requests.RequestException:
            raise UploadOutcomeUnknown("youtube.marker_lookup_failed") from None
        if response.status_code >= 400:
            raise UploadOutcomeUnknown("youtube.marker_lookup_failed")
        try:
            payload = response.json()
        except (TypeError, ValueError):
            raise UploadOutcomeUnknown("youtube.malformed_response") from None
        if not isinstance(payload, dict):
            raise UploadOutcomeUnknown("youtube.malformed_response")
        return payload

    def find_upload_by_marker(self, operation_marker: str) -> UploadResult | None:
        channels = self._get_json(
            _CHANNELS_URL, {"part": "contentDetails", "mine": "true"}
        ).get("items", [])
        if len(channels) != 1:
            raise UploadOutcomeUnknown("youtube.marker_lookup_failed")
        try:
            playlist_id = channels[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        except (KeyError, TypeError):
            raise UploadOutcomeUnknown("youtube.malformed_response") from None

        matches = []
        page_token = None
        for _ in range(self._max_lookup_pages):
            params = {
                "part": "contentDetails",
                "playlistId": playlist_id,
                "maxResults": 50,
            }
            if page_token:
                params["pageToken"] = page_token
            page = self._get_json(_PLAYLIST_ITEMS_URL, params)
            video_ids = [
                item.get("contentDetails", {}).get("videoId")
                for item in page.get("items", [])
            ]
            video_ids = [video_id for video_id in video_ids if video_id]
            if video_ids:
                videos = self._get_json(
                    _VIDEOS_URL,
                    {"part": "snippet", "id": ",".join(video_ids)},
                )
                matches.extend(
                    item["id"]
                    for item in videos.get("items", [])
                    if operation_marker in (item.get("snippet", {}).get("tags") or [])
                )
            page_token = page.get("nextPageToken")
            if not page_token:
                break
        if len(matches) > 1:
            raise UploadOutcomeUnknown("youtube.multiple_marker_matches")
        if not matches:
            return None
        return UploadResult(
            platform_video_id=matches[0],
            url=f"https://www.youtube.com/shorts/{matches[0]}",
        )

    def find_upload_by_id(
        self,
        platform_video_id: str,
        operation_marker: str,
        expected_account_id: str,
    ) -> UploadResult | None:
        payload = self._get_json(
            _VIDEOS_URL,
            {"part": "snippet", "id": platform_video_id},
        )
        items = payload.get("items", [])
        if len(items) != 1:
            return None
        item = items[0]
        snippet = item.get("snippet") or {}
        if (
            item.get("id") != platform_video_id
            or snippet.get("channelId") != expected_account_id
            or operation_marker not in (snippet.get("tags") or [])
        ):
            return None
        return UploadResult(
            platform_video_id=platform_video_id,
            url=f"https://www.youtube.com/shorts/{platform_video_id}",
        )
