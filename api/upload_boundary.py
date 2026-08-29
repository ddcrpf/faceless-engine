"""Pre-parser authentication and body cap for draft-reference uploads."""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Callable
from http.cookies import CookieError, SimpleCookie

from fastapi import HTTPException
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api import auth

DEFAULT_MAXIMUM_BODY_BYTES = 25 * 1024 * 1024 + 256 * 1024
_MEMORY_SPOOL_BYTES = 1024 * 1024
_REPLAY_CHUNK_BYTES = 1024 * 1024
_UPLOAD_PATH = re.compile(r"^/api/drafts/[^/]+/references/upload$")


class ReferenceUploadBoundaryMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        maximum_body_bytes: int = DEFAULT_MAXIMUM_BODY_BYTES,
        authenticate: Callable[[str | None], object] | None = None,
    ) -> None:
        self.app = app
        self.maximum_body_bytes = maximum_body_bytes
        self.authenticate = authenticate or _authenticate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not _is_reference_upload(scope):
            await self.app(scope, receive, send)
            return
        try:
            self.authenticate(_session_cookie(scope))
        except HTTPException as exc:
            await _send_json(send, exc.status_code, {"detail": exc.detail})
            return
        try:
            declared_length = _content_length(scope)
        except HTTPException as exc:
            await _send_json(send, exc.status_code, {"detail": exc.detail})
            return
        if declared_length is not None and declared_length > self.maximum_body_bytes:
            await _send_json(send, 422, {"detail": "The uploaded file is too large."})
            return
        with tempfile.SpooledTemporaryFile(max_size=_MEMORY_SPOOL_BYTES) as body:
            total = await _copy_bounded_body(receive, body, maximum=self.maximum_body_bytes)
            if total is None:
                await _send_json(send, 422, {"detail": "The uploaded file is too large."})
                return
            try:
                _validate_multipart_file_count(scope, body)
            except HTTPException as exc:
                await _send_json(send, exc.status_code, {"detail": exc.detail})
                return
            body.seek(0)
            replay = _BodyReplay(body, total)
            await self.app(scope, replay.receive, send)


def _authenticate(session_cookie: str | None) -> object:
    return auth.require_current_user(engine_session=session_cookie)


def _is_reference_upload(scope: Scope) -> bool:
    return (
        scope.get("type") == "http"
        and scope.get("method") == "POST"
        and bool(_UPLOAD_PATH.fullmatch(scope.get("path", "")))
    )


def _session_cookie(scope: Scope) -> str | None:
    values = [
        value.decode("latin-1")
        for name, value in scope.get("headers", [])
        if name.lower() == b"cookie"
    ]
    if not values:
        return None
    raw = "; ".join(values)
    if len(raw) > 8_192:
        raise HTTPException(401, "Invalid or expired session")
    parsed = SimpleCookie()
    try:
        parsed.load(raw)
    except CookieError:
        raise HTTPException(401, "Invalid or expired session") from None
    morsel = parsed.get("engine_session")
    return morsel.value if morsel is not None else None


def _content_length(scope: Scope) -> int | None:
    values = [
        value for name, value in scope.get("headers", []) if name.lower() == b"content-length"
    ]
    if not values:
        return None
    if len(values) != 1:
        raise HTTPException(422, "The upload size is invalid.")
    try:
        parsed = int(values[0].decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(422, "The upload size is invalid.") from None
    if parsed < 0:
        raise HTTPException(422, "The upload size is invalid.")
    return parsed


async def _copy_bounded_body(receive: Receive, body, *, maximum: int) -> int | None:
    total = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        if message["type"] != "http.request":
            continue
        chunk = message.get("body", b"")
        total += len(chunk)
        if total > maximum:
            return None
        body.write(chunk)
        if not message.get("more_body", False):
            return total


def _validate_multipart_file_count(scope: Scope, body) -> None:
    content_type = next(
        (value for name, value in scope.get("headers", []) if name.lower() == b"content-type"),
        None,
    )
    if content_type is None:
        return
    media_type, options = parse_options_header(content_type)
    if media_type.lower() != b"multipart/form-data":
        return
    boundary = options.get(b"boundary")
    if not boundary:
        raise HTTPException(422, "The multipart upload is invalid.")

    header_name = bytearray()
    header_value = bytearray()
    disposition: bytes | None = None
    file_parts = 0

    def on_header_begin() -> None:
        header_name.clear()
        header_value.clear()

    def on_header_field(data: bytes, start: int, end: int) -> None:
        header_name.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        header_value.extend(data[start:end])

    def on_header_end() -> None:
        nonlocal disposition
        if bytes(header_name).lower() == b"content-disposition":
            disposition = bytes(header_value)

    def on_headers_finished() -> None:
        nonlocal disposition, file_parts
        if disposition is not None:
            _, parameters = parse_options_header(disposition)
            if b"filename" in parameters:
                file_parts += 1
        disposition = None

    callbacks = {
        "on_header_begin": on_header_begin,
        "on_header_field": on_header_field,
        "on_header_value": on_header_value,
        "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished,
    }
    parser = MultipartParser(
        boundary,
        callbacks,
        max_header_count=8,
        max_header_size=4_224,
    )
    body.seek(0)
    try:
        while chunk := body.read(_REPLAY_CHUNK_BYTES):
            parser.write(chunk)
        parser.finalize()
    except (MultipartParseError, ValueError):
        raise HTTPException(422, "The multipart upload is invalid.") from None
    finally:
        body.seek(0)
    if file_parts != 1:
        raise HTTPException(422, "Exactly one upload file is required.")


class _BodyReplay:
    def __init__(self, body, total: int) -> None:
        self.body = body
        self.total = total
        self.sent = 0

    async def receive(self) -> Message:
        if self.sent >= self.total:
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk = self.body.read(min(_REPLAY_CHUNK_BYTES, self.total - self.sent))
        self.sent += len(chunk)
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": self.sent < self.total,
        }


async def _send_json(send: Send, status: int, value: dict) -> None:
    body = json.dumps(value, separators=(",", ":")).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
