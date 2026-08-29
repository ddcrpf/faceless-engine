from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import HTTPException

UPLOAD_SCOPE = {
    "type": "http",
    "asgi": {"version": "3.0"},
    "http_version": "1.1",
    "method": "POST",
    "scheme": "https",
    "path": "/api/drafts/draft-1/references/upload",
    "raw_path": b"/api/drafts/draft-1/references/upload",
    "query_string": b"",
    "server": ("testserver", 443),
    "client": ("127.0.0.1", 1234),
}


def _run_boundary(
    *,
    events: list[dict],
    headers: list[tuple[bytes, bytes]] | None = None,
    authenticate: Callable[[str | None], object] | None = None,
    maximum: int = 8,
):
    from api.upload_boundary import ReferenceUploadBoundaryMiddleware

    receive_calls = 0
    downstream_bodies = []
    sent = []

    async def downstream(scope, receive, send):
        body = b""
        while True:
            event = await receive()
            body += event.get("body", b"")
            if not event.get("more_body", False):
                break
        downstream_bodies.append(body)
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        nonlocal receive_calls
        receive_calls += 1
        if not events:
            raise AssertionError("middleware read beyond the request")
        return events.pop(0)

    async def send(event):
        sent.append(event)

    middleware = ReferenceUploadBoundaryMiddleware(
        downstream,
        maximum_body_bytes=maximum,
        authenticate=authenticate or (lambda cookie: object()),
    )
    scope = {**UPLOAD_SCOPE, "headers": headers or []}
    asyncio.run(middleware(scope, receive, send))
    status = next(event["status"] for event in sent if event["type"] == "http.response.start")
    return status, receive_calls, downstream_bodies


def _event(body: bytes, *, more: bool = False) -> dict:
    return {"type": "http.request", "body": body, "more_body": more}


def test_unauthenticated_upload_is_rejected_before_receive_or_multipart_parser():
    def reject(cookie):
        raise HTTPException(401, "Not authenticated")

    status, receive_calls, downstream = _run_boundary(
        events=[_event(b"unbounded body")], authenticate=reject
    )

    assert status == 401
    assert receive_calls == 0
    assert downstream == []


def test_chunked_upload_without_content_length_is_capped_before_parser():
    status, receive_calls, downstream = _run_boundary(
        events=[_event(b"1234", more=True), _event(b"5678", more=True), _event(b"9")]
    )

    assert status == 422
    assert receive_calls == 3
    assert downstream == []


def test_false_low_content_length_cannot_bypass_actual_receive_counter():
    status, _, downstream = _run_boundary(
        events=[_event(b"123456789")], headers=[(b"content-length", b"1")]
    )

    assert status == 422
    assert downstream == []


def test_declared_oversize_is_rejected_without_reading_body():
    status, receive_calls, downstream = _run_boundary(
        events=[_event(b"not read")], headers=[(b"content-length", b"9")]
    )

    assert status == 422
    assert receive_calls == 0
    assert downstream == []


def test_multiple_file_parts_share_one_total_boundary_before_parser():
    boundary = b"reference-boundary"
    multipart = (
        b"--" + boundary + b"\r\n"
        b'Content-Disposition: form-data; name="file"; filename="one.png"\r\n'
        b"Content-Type: image/png\r\n\r\n"
        b"one\r\n"
        b"--" + boundary + b"\r\n"
        b'Content-Disposition: form-data; name="file"; filename="two.png"\r\n'
        b"Content-Type: image/png\r\n\r\n"
        b"two\r\n"
        b"--" + boundary + b"--\r\n"
    )
    status, _, downstream = _run_boundary(
        events=[_event(multipart)],
        headers=[
            (b"content-type", b"multipart/form-data; boundary=" + boundary),
        ],
        maximum=len(multipart),
    )

    assert status == 422
    assert downstream == []


def test_bounded_body_is_replayed_exactly_once_to_multipart_parser():
    status, receive_calls, downstream = _run_boundary(
        events=[_event(b"1234", more=True), _event(b"5678")]
    )

    assert status == 204
    assert receive_calls == 2
    assert downstream == [b"12345678"]


def test_non_upload_route_is_not_read_or_limited():
    from api.upload_boundary import ReferenceUploadBoundaryMiddleware

    called = []
    receive_calls = 0

    async def downstream(scope, receive, send):
        called.append(scope["path"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        nonlocal receive_calls
        receive_calls += 1
        return _event(b"large body")

    sent = []

    async def send(event):
        sent.append(event)

    middleware = ReferenceUploadBoundaryMiddleware(
        downstream,
        maximum_body_bytes=1,
        authenticate=lambda cookie: object(),
    )
    scope = {**UPLOAD_SCOPE, "path": "/api/projects", "headers": []}
    asyncio.run(middleware(scope, receive, send))

    assert called == ["/api/projects"]
    assert receive_calls == 0
