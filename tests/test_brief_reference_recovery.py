from __future__ import annotations

import io
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema
from tests.brief_reference_helpers import png_bytes, upload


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
        _seed_member_draft(conn)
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
        _seed_member_draft(conn)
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


def test_upload_replay_and_stale_revision_never_create_another_object(client_and_draft):
    client, draft_id, fake_storage = client_and_draft
    first = upload(client, draft_id, key="upload-once", content=png_bytes(), mime="image/png")
    replay = upload(client, draft_id, key="upload-once", content=png_bytes(), mime="image/png")
    stale = upload(client, draft_id, key="upload-stale", content=png_bytes(), mime="image/png")

    assert first.status_code == replay.status_code == 201
    assert replay.json() == first.json()
    assert stale.status_code == 409
    assert len(fake_storage._store) == 1


def test_replay_transaction_failure_never_deletes_preexisting_object(client_and_draft, monkeypatch):
    client, draft_id, fake_storage = client_and_draft
    first = upload(
        client, draft_id, key="replay-commit-failure", content=png_bytes(), mime="image/png"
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

    monkeypatch.setattr("api.routes.brief_references.tx", failing_read_transaction)
    replay = upload(
        client, draft_id, key="replay-commit-failure", content=png_bytes(), mime="image/png"
    )

    assert replay.status_code == 409
    assert set(fake_storage._store) == stored_keys


def test_commit_succeeded_ack_lost_reconciles_without_deleting_object(
    client_and_draft, monkeypatch
):
    client, draft_id, fake_storage = client_and_draft
    from engine import db

    original_tx = db.tx
    calls = 0

    @contextmanager
    def commit_then_lose_ack():
        nonlocal calls
        calls += 1
        if calls == 1:
            with db.engine().begin() as conn:
                yield conn
            raise SQLAlchemyError("commit acknowledgement lost")
        with original_tx() as conn:
            yield conn

    monkeypatch.setattr("api.routes.brief_references.tx", commit_then_lose_ack)
    response = upload(client, draft_id, key="ack-lost", content=png_bytes(), mime="image/png")

    assert response.status_code == 201
    reference_id = response.json()["reference"]["id"]
    storage_key = f"drafts/{draft_id}/references/{reference_id}"
    assert storage_key in fake_storage._store

    monkeypatch.setattr("api.routes.brief_references.tx", original_tx)
    replay = upload(client, draft_id, key="ack-lost", content=png_bytes(), mime="image/png")
    assert replay.status_code == 201
    assert replay.json() == response.json()
    assert storage_key in fake_storage._store


def test_rolled_back_upload_is_deleted_after_fresh_reconciliation(client_and_draft, monkeypatch):
    client, draft_id, fake_storage = client_and_draft
    from engine import db

    original_tx = db.tx
    calls = 0

    @contextmanager
    def rollback_then_reconcile():
        nonlocal calls
        calls += 1
        if calls == 1:
            with db.engine().connect() as conn:
                conn.exec_driver_sql("BEGIN")
                try:
                    yield conn
                finally:
                    conn.rollback()
            raise SQLAlchemyError("transaction rolled back")
        with original_tx() as conn:
            yield conn

    monkeypatch.setattr("api.routes.brief_references.tx", rollback_then_reconcile)
    response = upload(client, draft_id, key="rolled-back", content=png_bytes(), mime="image/png")

    assert response.status_code == 409
    assert fake_storage._store == {}


def test_unavailable_reconciliation_preserves_deterministic_object(client_and_draft, monkeypatch):
    client, draft_id, fake_storage = client_and_draft
    from engine import db

    calls = 0

    @contextmanager
    def rollback_then_database_unavailable():
        nonlocal calls
        calls += 1
        if calls == 1:
            with db.engine().connect() as conn:
                conn.exec_driver_sql("BEGIN")
                try:
                    yield conn
                finally:
                    conn.rollback()
            raise SQLAlchemyError("transaction rolled back")
        raise SQLAlchemyError("outcome lookup unavailable")
        yield

    monkeypatch.setattr("api.routes.brief_references.tx", rollback_then_database_unavailable)
    response = upload(
        client, draft_id, key="outcome-unavailable", content=png_bytes(), mime="image/png"
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Upload outcome is being reconciled. Retry with the same operation key."
    }
    assert len(fake_storage._store) == 1
