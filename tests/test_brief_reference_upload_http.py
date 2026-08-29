from __future__ import annotations

import pytest

from tests.brief_reference_helpers import allowed_uploads, png_bytes, upload


def test_upload_detects_signature_and_uses_server_generated_key(client_and_draft):
    client, draft_id, fake_storage = client_and_draft

    response = upload(
        client,
        draft_id,
        key="upload-png",
        content=png_bytes(),
        filename="../../payload.exe",
        mime="application/octet-stream",
    )

    assert response.status_code == 201
    reference = response.json()["reference"]
    assert reference["media_type"] == "image/png"
    assert "storage_uri" not in reference
    assert list(fake_storage._store) == [f"drafts/{draft_id}/references/{reference['id']}"]


@pytest.mark.parametrize(("content", "expected_type"), allowed_uploads())
def test_upload_accepts_exactly_supported_structural_types(
    client_and_draft, content, expected_type
):
    client, draft_id, _ = client_and_draft

    response = upload(
        client,
        draft_id,
        key=f"allowed-{expected_type}",
        content=content,
        mime="application/octet-stream",
    )

    assert response.status_code == 201
    assert response.json()["reference"]["media_type"] == expected_type


@pytest.mark.parametrize(
    ("content", "filename", "mime"),
    [
        (b"MZ" + b"\x00" * 64, "photo.png", "image/png"),
        (b"#!/bin/sh\necho unsafe", "track.mp3", "audio/mpeg"),
        (b"\xff\xd8\xff\xe0\x00\x10\xff\xd9", "broken.jpg", "image/jpeg"),
        (
            b"RIFF\x10\x00\x00\x00WEBPVP8L\x64\x00\x00\x00xxxx",
            "broken.webp",
            "image/webp",
        ),
        (
            b"\xff\xfb\x90\x64" + b"\x00" * 413 + b"MZpayload",
            "polyglot.mp3",
            "audio/mpeg",
        ),
        (png_bytes(), "document.pdf", "application/pdf"),
        (b"%PDF-1.7\nbody\n%%EOF\nMZpayload", "source.pdf", "application/pdf"),
    ],
)
def test_upload_rejects_executable_polyglot_and_claimed_mime_mismatch(
    client_and_draft, content, filename, mime
):
    client, draft_id, fake_storage = client_and_draft

    response = upload(
        client,
        draft_id,
        key=f"invalid-{filename}",
        content=content,
        filename=filename,
        mime=mime,
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The uploaded file type is not allowed."}
    assert fake_storage._store == {}
