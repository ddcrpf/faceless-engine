from __future__ import annotations

import io
import struct
import zlib
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema

MIB = 1024 * 1024


@pytest.fixture()
def client_and_draft(tmp_path, monkeypatch, fake_storage):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'references.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from engine import db

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.projects.insert().values(
                id="project-1",
                display_name="Reference project",
                platform="youtube",
                timezone="UTC",
                status="active",
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="member-1", project_id="project-1", user_id="dev-user"
            )
        )
        from engine.briefs.service import create_draft

        draft = create_draft(
            conn,
            actor_id="dev-user",
            project_id="project-1",
            operation_key="create-reference-draft",
            request={"brief": {"core_idea": "भारत की पहली रेल"}},
        )

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as client:
        yield client, draft["id"], fake_storage
    db.reset_engine()


def _reference_body(**overrides):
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
    assert response.json() == {
        "detail": "Publication use must match the selected rights intent."
    }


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


def _png_bytes() -> bytes:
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


def _allowed_uploads():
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
    mp4 = struct.pack(">I4s4sI4s", 20, b"ftyp", b"isom", 0, b"isom")
    return [
        (b"\xff\xd8\xff\xe0\x00\x02\xff\xd9", "image/jpeg"),
        (_png_bytes(), "image/png"),
        (webp, "image/webp"),
        (b"\xff\xfb\x90\x64" + b"\x00" * 413, "audio/mpeg"),
        (wav, "audio/wav"),
        (mp4, "video/mp4"),
        (b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n", "application/pdf"),
    ]


def _upload(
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
    assert list(fake_storage._store) == [
        f"drafts/{draft_id}/references/{reference['id']}"
    ]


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

    prefix = b"%PDF-1.7\n"
    suffix = b"\n%%EOF\n"
    exact = prefix + b" " * (MAX_UPLOAD_BYTES - len(prefix) - len(suffix)) + suffix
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
            uploader=lambda path, key: uploads.append((path.stat().st_size, key))
            or f"s3://fake/{key}",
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


def test_upload_failure_rolls_back_revision_and_cleans_temp_file(tmp_db):
    from engine.briefs.references import ReferenceStorageError, store_upload

    temp_path = None

    def fail_upload(path, key):
        nonlocal temp_path
        temp_path = Path(path)
        raise RuntimeError("storage unavailable")

    with tmp_db.tx() as conn:
        _seed_member_draft(conn)
        with pytest.raises(ReferenceStorageError, match="could not be completed"):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="failed-upload",
                stream=io.BytesIO(_png_bytes()),
                filename="reference.png",
                claimed_media_type="image/png",
                request={
                    "display_name": "Reference",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                },
                uploader=fail_upload,
                key_deleter=lambda key: None,
            )
        revision = conn.execute(
            select(schema.production_drafts.c.revision).where(
                schema.production_drafts.c.id == "draft-1"
            )
        ).scalar_one()
        reference_count = conn.execute(
            select(func.count()).select_from(schema.production_draft_references)
        ).scalar_one()

    assert temp_path is not None
    assert not temp_path.exists()
    assert revision == 1
    assert reference_count == 0


def test_ambiguous_storage_failure_deletes_deterministic_object(tmp_db):
    from engine.briefs.references import ReferenceStorageError, store_upload
    from engine.storage import FakeStorage

    fake = FakeStorage()

    def upload_then_fail(path, key):
        fake.upload(path, key)
        raise RuntimeError("response lost")

    with tmp_db.tx() as conn:
        _seed_member_draft(conn)
        with pytest.raises(ReferenceStorageError):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="ambiguous-upload",
                stream=io.BytesIO(_png_bytes()),
                filename="reference.png",
                claimed_media_type="image/png",
                request={
                    "display_name": "Reference",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                },
                uploader=upload_then_fail,
                key_deleter=fake.delete_key,
            )

    assert fake._store == {}


def test_database_failure_after_upload_compensates_object_and_metadata(
    tmp_db, monkeypatch
):
    from engine.briefs import references
    from engine.briefs.operations import OperationConflict
    from engine.storage import FakeStorage

    fake = FakeStorage()

    def fail_projection(*args, **kwargs):
        raise SQLAlchemyError("forced database failure")

    monkeypatch.setattr(references, "_reference_row", fail_projection)
    with tmp_db.tx() as conn:
        _seed_member_draft(conn)
        with pytest.raises(OperationConflict):
            references.store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="db-failure",
                stream=io.BytesIO(_png_bytes()),
                filename="reference.png",
                claimed_media_type="image/png",
                request={
                    "display_name": "Reference",
                    "intended_use": "creator_owned",
                    "rights_status": "creator_declared",
                },
                uploader=fake.upload,
                deleter=fake.delete,
            )
        revision = conn.execute(
            select(schema.production_drafts.c.revision).where(
                schema.production_drafts.c.id == "draft-1"
            )
        ).scalar_one()
        reference_count = conn.execute(
            select(func.count()).select_from(schema.production_draft_references)
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count()).select_from(schema.draft_operations)
        ).scalar_one()

    assert fake._store == {}
    assert revision == 1
    assert reference_count == 0
    assert operation_count == 0


def test_upload_replay_and_stale_revision_never_create_another_object(client_and_draft):
    client, draft_id, fake_storage = client_and_draft
    first = _upload(client, draft_id, key="upload-once", content=_png_bytes(), mime="image/png")
    replay = _upload(client, draft_id, key="upload-once", content=_png_bytes(), mime="image/png")
    stale = _upload(client, draft_id, key="upload-stale", content=_png_bytes(), mime="image/png")

    assert first.status_code == replay.status_code == 201
    assert replay.json() == first.json()
    assert stale.status_code == 409
    assert len(fake_storage._store) == 1


def test_replay_transaction_failure_never_deletes_preexisting_object(
    client_and_draft, monkeypatch
):
    client, draft_id, fake_storage = client_and_draft
    first = _upload(
        client, draft_id, key="replay-commit-failure", content=_png_bytes(), mime="image/png"
    )
    assert first.status_code == 201
    stored_keys = set(fake_storage._store)

    from engine import db

    @contextmanager
    def failing_read_transaction():
        with db.engine().connect() as conn:
            transaction = conn.begin()
            try:
                yield conn
            finally:
                transaction.rollback()
            raise SQLAlchemyError("commit outcome unavailable")

    monkeypatch.setattr(
        "api.routes.brief_references.tx", failing_read_transaction
    )
    replay = _upload(
        client, draft_id, key="replay-commit-failure", content=_png_bytes(), mime="image/png"
    )

    assert replay.status_code == 409
    assert set(fake_storage._store) == stored_keys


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
    missing_key = client.post(
        f"/api/drafts/{draft_id}/references", json=_reference_body()
    )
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
        schema.users.insert().values(
            id="user-1", email="user-1@example.com", display_name="User"
        )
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
