from __future__ import annotations

import io
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema
from tests.brief_reference_helpers import png_bytes, seed_member_draft


def test_upload_failure_rolls_back_revision_and_cleans_temp_file(tmp_db):
    from engine.briefs.references import ReferenceStorageError, store_upload

    temp_path = None

    def fail_upload(path, key):
        nonlocal temp_path
        temp_path = Path(path)
        raise RuntimeError("storage unavailable")

    with tmp_db.tx() as conn:
        seed_member_draft(conn)
        with pytest.raises(ReferenceStorageError, match="could not be completed"):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="failed-upload",
                stream=io.BytesIO(png_bytes()),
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
        seed_member_draft(conn)
        with pytest.raises(ReferenceStorageError):
            store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="ambiguous-upload",
                stream=io.BytesIO(png_bytes()),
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


def test_database_failure_after_upload_compensates_object_and_metadata(tmp_db, monkeypatch):
    from engine.briefs import references
    from engine.briefs.operations import OperationConflict
    from engine.storage import FakeStorage

    fake = FakeStorage()

    def fail_projection(*args, **kwargs):
        raise SQLAlchemyError("forced database failure")

    monkeypatch.setattr(references, "_reference_row", fail_projection)
    with tmp_db.tx() as conn:
        seed_member_draft(conn)
        with pytest.raises(OperationConflict):
            references.store_upload(
                conn,
                actor_id="user-1",
                draft_id="draft-1",
                expected_revision=1,
                operation_key="db-failure",
                stream=io.BytesIO(png_bytes()),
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
