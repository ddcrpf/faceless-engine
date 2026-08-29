from __future__ import annotations

import io

import pytest
from sqlalchemy import func, select

from engine import schema
from tests.brief_reference_helpers import (
    allowed_uploads as _allowed_uploads,
)
from tests.brief_reference_helpers import (
    png_bytes as _png_bytes,
)
from tests.brief_reference_helpers import (
    reference_body as _reference_body,
)
from tests.brief_reference_helpers import (
    upload as _upload,
)
from tests.reference_fixtures import pdf_bytes

MIB = 1024 * 1024


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://user:password@example.com/private",
        "https://localhost/internal",
        "https://[::1]/internal",
        "https://[fc00::1]/internal",
        "https://[fe80::1]/internal",
        "https://[2001:db8::1]/reserved",
        "https://10.0.0.1/internal",
        "https://172.16.0.1/internal",
        "https://192.168.1.1/internal",
        "https://0.0.0.0/internal",
        "https://224.0.0.1/multicast",
        "https://2130706433/internal",
        "https://127.1/internal",
        "https://[::ffff:127.0.0.1]/internal",
        "https://bad_host.example/source",
        "https://example.com:invalid/source",
        "https:///missing-host",
    ],
)
def test_unsafe_reference_urls_are_rejected(client_and_draft, url):
    client, draft_id, _ = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": f"unsafe-{abs(hash(url))}"},
        json=_reference_body(source_kind="url", source_value=url),
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "This reference URL is not allowed."}


def test_url_is_stored_without_network_fetch(client_and_draft, monkeypatch):
    client, draft_id, _ = client_and_draft

    def deny_network(*args, **kwargs):
        raise AssertionError("reference URLs must never be fetched")

    monkeypatch.setattr("requests.get", deny_network)
    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "safe-url"},
        json=_reference_body(
            source_kind="url",
            source_value="https://archive.example/public-domain?id=7",
            intended_use="public_domain",
            rights_status="public_domain",
        ),
    )

    assert response.status_code == 201
    assert response.json()["reference"]["source"] == {
        "kind": "url",
        "value": "https://archive.example/public-domain?id=7",
    }
    assert response.json()["reference"]["may_publish"] is True


def test_inspiration_only_reference_cannot_be_marked_publishable(client_and_draft):
    client, draft_id, _ = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "reference-1"},
        json=_reference_body(may_publish=True),
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Publication use must match the selected rights intent."}


@pytest.mark.parametrize(
    ("intended_use", "rights_status", "may_publish"),
    [
        ("inspiration_only", "creator_declared", False),
        ("creator_owned", "creator_declared", True),
        ("licensed", "licensed", True),
        ("public_domain", "public_domain", True),
        ("rights_review_required", None, False),
    ],
)
def test_exact_rights_intents_derive_publishability(
    client_and_draft, intended_use, rights_status, may_publish
):
    client, draft_id, _ = client_and_draft
    body = _reference_body(intended_use=intended_use, rights_status=rights_status)

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": f"rights-{intended_use}"},
        json=body,
    )

    assert response.status_code == 201
    reference = response.json()["reference"]
    assert reference["intended_use"] == intended_use
    assert reference["may_publish"] is may_publish
    assert "storage_uri" not in reference


def test_reference_replay_and_stale_revision_do_not_duplicate_metadata(client_and_draft):
    client, draft_id, _ = client_and_draft
    headers = {"Idempotency-Key": "same-reference"}
    body = _reference_body()

    first = client.post(f"/api/drafts/{draft_id}/references", headers=headers, json=body)
    replay = client.post(f"/api/drafts/{draft_id}/references", headers=headers, json=body)
    stale = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "stale-reference"},
        json=_reference_body(display_name="Stale"),
    )

    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert stale.status_code == 409
    assert stale.json()["detail"]["message"] == "Draft changed elsewhere."
    assert stale.json()["detail"]["latest_revision"] == 2
    from engine.db import tx

    with tx() as conn:
        reference_count = conn.execute(
            select(func.count()).select_from(schema.production_draft_references)
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.operation_key == "same-reference")
        ).scalar_one()
        revision = conn.execute(
            select(schema.production_drafts.c.revision).where(
                schema.production_drafts.c.id == draft_id
            )
        ).scalar_one()

    assert reference_count == 1
    assert operation_count == 1
    assert revision == 2


def test_reference_operation_key_cannot_be_reused_with_different_content(client_and_draft):
    client, draft_id, _ = client_and_draft
    headers = {"Idempotency-Key": "reference-conflict"}
    first = client.post(
        f"/api/drafts/{draft_id}/references",
        headers=headers,
        json=_reference_body(),
    )
    conflict = client.post(
        f"/api/drafts/{draft_id}/references",
        headers=headers,
        json=_reference_body(source_value="Different content"),
    )

    assert first.status_code == 201
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "This operation key is already in use."}


def test_non_member_cannot_discover_or_mutate_reference(client_and_draft, monkeypatch):
    client, draft_id, _ = client_and_draft
    from api import auth
    from engine.authentication import CurrentUser

    monkeypatch.setattr(
        auth,
        "dev_current_user",
        lambda: CurrentUser(id="outsider", email="outsider@example.com", display_name=None),
    )
    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "outsider-reference"},
        json=_reference_body(),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Draft not found."}


def test_reference_routes_require_authentication(client_and_draft, monkeypatch):
    client, draft_id, _ = client_and_draft
    monkeypatch.setenv("AUTH_MODE", "private_beta")

    response = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "unauthenticated-reference"},
        json=_reference_body(),
    )

    assert response.status_code == 401


def test_upload_detects_signature_and_uses_server_generated_key(client_and_draft):
    client, draft_id, fake_storage = client_and_draft

    response = _upload(
        client,
        draft_id,
        key="upload-png",
        content=_png_bytes(),
        filename="../../payload.exe",
        mime="application/octet-stream",
    )

    assert response.status_code == 201
    reference = response.json()["reference"]
    assert reference["media_type"] == "image/png"
    assert "storage_uri" not in reference
    assert list(fake_storage._store) == [f"drafts/{draft_id}/references/{reference['id']}"]


@pytest.mark.parametrize(("content", "expected_type"), _allowed_uploads())
def test_upload_accepts_exactly_supported_structural_types(
    client_and_draft, content, expected_type
):
    client, draft_id, _ = client_and_draft

    response = _upload(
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
        (_png_bytes(), "document.pdf", "application/pdf"),
        (b"%PDF-1.7\nbody\n%%EOF\nMZpayload", "source.pdf", "application/pdf"),
    ],
)
def test_upload_rejects_executable_polyglot_and_claimed_mime_mismatch(
    client_and_draft, content, filename, mime
):
    client, draft_id, fake_storage = client_and_draft

    response = _upload(
        client, draft_id, key=f"invalid-{filename}", content=content, filename=filename, mime=mime
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The uploaded file type is not allowed."}
    assert fake_storage._store == {}


def test_upload_limit_is_enforced_while_streaming(tmp_db, monkeypatch, tmp_path):
    from engine.briefs.references import ReferenceValidationError, store_upload

    class GuardedStream(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= MIB
            return super().read(size)

    uploaded = []
    monkeypatch.setattr("engine.briefs.references.MAX_UPLOAD_BYTES", 8)
    with tmp_db.tx() as conn:
        _seed_member_draft(conn)
        with pytest.raises(ReferenceValidationError, match="too large"):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="too-large",
                stream=GuardedStream(_png_bytes()),
                filename="reference.png",
                claimed_media_type="image/png",
                request={
                    "display_name": "Reference",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                },
                uploader=lambda path, key: uploaded.append((path, key)),
            )

    assert uploaded == []


def test_exact_25_mib_upload_is_allowed_and_next_byte_is_refused(tmp_db):
    from engine.briefs.references import MAX_UPLOAD_BYTES, ReferenceValidationError, store_upload

    valid_pdf = pdf_bytes()
    exact = valid_pdf + b" " * (MAX_UPLOAD_BYTES - len(valid_pdf))
    uploads = []
    with tmp_db.tx() as conn:
        _seed_member_draft(conn)
        accepted = store_upload(
            conn,
            actor_id="user-1",
            draft_id="draft-1",
            expected_revision=1,
            operation_key="exact-limit",
            stream=io.BytesIO(exact),
            filename="source.pdf",
            claimed_media_type="application/pdf",
            request={
                "display_name": "Track",
                "intended_use": "creator_owned",
                "rights_status": "creator_declared",
            },
            uploader=lambda path, key: (
                uploads.append((path.stat().st_size, key)) or f"s3://fake/{key}"
            ),
        )

    assert accepted["reference"]["media_type"] == "application/pdf"
    assert uploads[0][0] == MAX_UPLOAD_BYTES

    with tmp_db.tx() as conn:
        conn.execute(
            schema.production_drafts.insert().values(
                id="draft-2",
                project_id="project-1",
                created_by_user_id="user-1",
                revision=1,
                status="editable",
            )
        )
        with pytest.raises(ReferenceValidationError, match="too large"):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-2",
                expected_revision=1,
                operation_key="over-limit",
                stream=io.BytesIO(exact + b"\x00"),
                filename="source.pdf",
                claimed_media_type="application/pdf",
                request={
                    "display_name": "Track",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                },
                uploader=lambda path, key: pytest.fail("oversize upload reached storage"),
            )


def test_remove_is_revision_safe_replayable_and_does_not_expose_storage_key(client_and_draft):
    client, draft_id, _ = client_and_draft
    added = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "add-remove"},
        json=_reference_body(),
    ).json()
    reference_id = added["reference"]["id"]
    headers = {"Idempotency-Key": "remove-reference"}

    removed = client.request(
        "DELETE",
        f"/api/drafts/{draft_id}/references/{reference_id}",
        headers=headers,
        json={"expected_revision": 2},
    )
    replay = client.request(
        "DELETE",
        f"/api/drafts/{draft_id}/references/{reference_id}",
        headers=headers,
        json={"expected_revision": 2},
    )

    assert removed.status_code == 200
    assert replay.json() == removed.json()
    assert removed.json() == {"removed": True, "draft_revision": 3}


def test_missing_reference_removal_rolls_back_revision(client_and_draft):
    client, draft_id, _ = client_and_draft

    response = client.request(
        "DELETE",
        f"/api/drafts/{draft_id}/references/missing",
        headers={"Idempotency-Key": "remove-missing"},
        json={"expected_revision": 1},
    )

    assert response.status_code == 404
    from engine.db import tx

    with tx() as conn:
        revision = conn.execute(
            select(schema.production_drafts.c.revision).where(
                schema.production_drafts.c.id == draft_id
            )
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.operation_key == "remove-missing")
        ).scalar_one()

    assert revision == 1
    assert operation_count == 0


def test_multipart_content_length_is_bounded_before_storage(client_and_draft):
    client, draft_id, fake_storage = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references/upload",
        headers={
            "Idempotency-Key": "oversize-header",
            "Content-Length": str(26 * MIB),
        },
        data={
            "expected_revision": "1",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": ("reference.png", _png_bytes(), "image/png")},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The uploaded file is too large."}
    assert fake_storage._store == {}


def test_negative_multipart_content_length_is_rejected(client_and_draft):
    client, draft_id, fake_storage = client_and_draft

    response = client.post(
        f"/api/drafts/{draft_id}/references/upload",
        headers={"Idempotency-Key": "negative-size", "Content-Length": "-1"},
        data={
            "expected_revision": "1",
            "intended_use": "creator_owned",
            "rights_status": "creator_declared",
        },
        files={"file": ("reference.png", _png_bytes(), "image/png")},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The upload size is invalid."}
    assert fake_storage._store == {}


def test_idempotency_key_and_bounded_inputs_are_required(client_and_draft):
    client, draft_id, _ = client_and_draft
    missing_key = client.post(f"/api/drafts/{draft_id}/references", json=_reference_body())
    too_long = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "x" * 257},
        json=_reference_body(),
    )
    huge_description = client.post(
        f"/api/drafts/{draft_id}/references",
        headers={"Idempotency-Key": "huge-description"},
        json=_reference_body(source_value="x" * 10_001),
    )

    assert missing_key.status_code == 422
    assert too_long.status_code == 422
    assert huge_description.status_code == 422


def _seed_member_draft(conn):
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
