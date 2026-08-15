import pytest

from engine.platforms.youtube_resumable import (
    UploadOutcomeUnknown,
    YouTubeResumableTransport,
)


class Response:
    status_code = 200
    headers = {}

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class Session:
    def __init__(self, payloads):
        self.responses = [Response(payload) for payload in payloads]
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def _payloads(marker, first_id, second_id):
    return [
        {
            "items": [
                {
                    "id": "UC123",
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU123"}},
                }
            ]
        },
        {
            "items": [
                {"contentDetails": {"videoId": first_id}},
                {"contentDetails": {"videoId": second_id}},
            ]
        },
        {
            "items": [
                {"id": first_id, "snippet": {"tags": ["different"]}},
                {"id": second_id, "snippet": {"tags": [marker]}},
            ]
        },
    ]


def _transport(session):
    return YouTubeResumableTransport(access_token="token", session=session)


def test_find_marker_searches_only_authenticated_uploads_playlist():
    marker = "faceless-engine-op:operation-6"
    session = Session(_payloads(marker, "other", "matched"))

    result = _transport(session).find_upload_by_marker(marker)

    assert result.platform_video_id == "matched"
    assert session.calls[0][1]["params"] == {
        "part": "contentDetails",
        "mine": "true",
    }
    assert session.calls[1][1]["params"]["playlistId"] == "UU123"


def test_marker_lookup_rejects_multiple_exact_matches():
    marker = "faceless-engine-op:operation-7"
    payloads = _payloads(marker, "one", "two")
    payloads[2]["items"][0]["snippet"]["tags"] = [marker]
    session = Session(payloads)

    with pytest.raises(UploadOutcomeUnknown) as captured:
        _transport(session).find_upload_by_marker(marker)

    assert captured.value.code == "youtube.multiple_marker_matches"
