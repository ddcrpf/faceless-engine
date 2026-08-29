from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from engine import schema
from tests.brief_reference_helpers import png_bytes, upload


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


def test_membership_revoked_after_commit_preserves_upload_without_exposing_result(
    client_and_draft, monkeypatch
):
    client, draft_id, fake_storage = client_and_draft
    from engine import db

    original_tx = db.tx
    calls = 0

    @contextmanager
    def commit_revoke_membership_then_lose_ack():
        nonlocal calls
        calls += 1
        if calls == 1:
            with db.engine().begin() as conn:
                yield conn
            with db.engine().begin() as conn:
                conn.execute(
                    schema.project_members.delete().where(
                        schema.project_members.c.project_id == "project-1",
                        schema.project_members.c.user_id == "dev-user",
                    )
                )
            raise SQLAlchemyError("commit acknowledgement lost")
        with original_tx() as conn:
            yield conn

    monkeypatch.setattr("api.routes.brief_references.tx", commit_revoke_membership_then_lose_ack)
    response = upload(
        client,
        draft_id,
        key="revoked-after-commit",
        content=png_bytes(),
        mime="image/png",
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Upload outcome is being reconciled. Retry with the same operation key."
    }
    assert len(fake_storage._store) == 1
    assert draft_id not in response.text
    assert "Reference project" not in response.text
    with original_tx() as conn:
        assert (
            conn.execute(
                select(func.count()).select_from(schema.production_draft_references)
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(select(func.count()).select_from(schema.draft_operations)).scalar_one()
            == 2
        )


def test_reconciliation_actor_scope_does_not_reveal_another_users_operation(client_and_draft):
    client, draft_id, _ = client_and_draft
    response = upload(
        client,
        draft_id,
        key="actor-scoped-reconciliation",
        content=png_bytes(),
        mime="image/png",
    )
    assert response.status_code == 201

    from engine import db
    from engine.briefs.references import reconcile_upload_operation

    with db.tx() as conn:
        request_hash = conn.execute(
            select(schema.draft_operations.c.request_hash).where(
                schema.draft_operations.c.actor_user_id == "dev-user",
                schema.draft_operations.c.operation_key == "actor-scoped-reconciliation",
            )
        ).scalar_one()
        outcome = reconcile_upload_operation(
            conn,
            actor_id="different-user",
            draft_id=draft_id,
            operation_key="actor-scoped-reconciliation",
            expected_request_hash=request_hash,
        )

    assert outcome.state == "absent"
    assert outcome.result is None


def test_reconciliation_hash_mismatch_is_uncertain_and_never_returns_result(
    client_and_draft,
):
    client, draft_id, _ = client_and_draft
    response = upload(
        client,
        draft_id,
        key="hash-scoped-reconciliation",
        content=png_bytes(),
        mime="image/png",
    )
    assert response.status_code == 201

    from engine import db
    from engine.briefs.references import reconcile_upload_operation

    with db.tx() as conn:
        outcome = reconcile_upload_operation(
            conn,
            actor_id="dev-user",
            draft_id=draft_id,
            operation_key="hash-scoped-reconciliation",
            expected_request_hash="0" * 64,
        )

    assert outcome.state == "uncertain"
    assert outcome.result is None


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
