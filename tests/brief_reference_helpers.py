from __future__ import annotations

import struct
import zlib

from engine import schema
from tests.reference_fixtures import mp4_bytes, pdf_bytes


def reference_body(**overrides):
    body = {
        "expected_revision": 1,
        "source_kind": "description",
        "source_value": "Use the pacing only",
        "display_name": "Pacing reference",
        "intended_use": "inspiration_only",
        "rights_status": "creator_declared",
    }
    body.update(overrides)
    return body


def png_bytes() -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        signature
        + chunk(b"IHDR", ihdr_data)
        + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        + chunk(b"IEND", b"")
    )


def allowed_uploads():
    wav_payload = b"\x00\x00"
    wav = (
        b"RIFF"
        + struct.pack("<I", 36 + len(wav_payload))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
        + b"data"
        + struct.pack("<I", len(wav_payload))
        + wav_payload
    )
    webp_chunk = b"VP8L" + struct.pack("<I", 5) + b"/\x00\x00\x00\x00" + b"\x00"
    webp = b"RIFF" + struct.pack("<I", 4 + len(webp_chunk)) + b"WEBP" + webp_chunk
    return [
        (b"\xff\xd8\xff\xe0\x00\x02\xff\xd9", "image/jpeg"),
        (png_bytes(), "image/png"),
        (webp, "image/webp"),
        (b"\xff\xfb\x90\x64" + b"\x00" * 413, "audio/mpeg"),
        (wav, "audio/wav"),
        (mp4_bytes(), "video/mp4"),
        (pdf_bytes(), "application/pdf"),
    ]


def upload(
    client,
    draft_id,
    *,
    key,
    content,
    filename="reference.bin",
    mime="application/octet-stream",
):
    return client.post(
        f"/api/drafts/{draft_id}/references/upload",
        headers={"Idempotency-Key": key},
        data={
            "expected_revision": "1",
            "display_name": "Uploaded source",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": (filename, content, mime)},
    )


def seed_member_draft(conn) -> None:
    conn.execute(
        schema.users.insert().values(id="user-1", email="user-1@example.com", display_name="User")
    )
    conn.execute(
        schema.projects.insert().values(
            id="project-1",
            display_name="Project",
            platform="youtube",
            timezone="UTC",
            status="active",
        )
    )
    conn.execute(
        schema.project_members.insert().values(
            id="member-1", project_id="project-1", user_id="user-1"
        )
    )
    conn.execute(
        schema.production_drafts.insert().values(
            id="draft-1",
            project_id="project-1",
            created_by_user_id="user-1",
            revision=1,
            status="editable",
        )
    )
