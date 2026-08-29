from __future__ import annotations

import io

import pytest

from engine import schema
from tests.brief_reference_helpers import png_bytes, seed_member_draft
from tests.reference_fixtures import pdf_bytes

MIB = 1024 * 1024


def test_upload_limit_is_enforced_while_streaming(tmp_db, monkeypatch):
    from engine.briefs.references import ReferenceValidationError, store_upload

    class GuardedStream(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= MIB
            return super().read(size)

    uploaded = []
    monkeypatch.setattr("engine.briefs.references.MAX_UPLOAD_BYTES", 8)
    with tmp_db.tx() as conn:
        seed_member_draft(conn)
        with pytest.raises(ReferenceValidationError, match="too large"):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="too-large",
                stream=GuardedStream(png_bytes()),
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
        seed_member_draft(conn)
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
