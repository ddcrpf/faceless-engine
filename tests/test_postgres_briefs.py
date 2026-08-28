from __future__ import annotations

import os
import threading

import pytest
from sqlalchemy import create_engine, func, select

from engine import schema
from engine.briefs import operations
from engine.briefs.service import archive_draft, create_draft, update_draft

pytestmark = pytest.mark.postgres


@pytest.fixture()
def postgres_engine():
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    engine = create_engine(url, pool_pre_ping=True)
    schema.metadata.drop_all(engine)
    schema.metadata.create_all(engine)
    yield engine
    schema.metadata.drop_all(engine)
    engine.dispose()


def _seed_draft(engine, *, kind: str) -> dict:
    with engine.begin() as conn:
        conn.execute(
            schema.users.insert().values(
                id="user-1", email="user-1@example.com", display_name="user-1"
            )
        )
        conn.execute(
            schema.projects.insert().values(
                id="project-1",
                display_name="project-1",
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
        return create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key=f"create-{kind}",
            request={"brief": {"core_idea": f"Concurrent {kind}"}},
        )


@pytest.mark.parametrize("kind", ["update", "archive"])
def test_concurrent_identical_mutation_replays_one_result(
    postgres_engine, monkeypatch, kind
):
    draft = _seed_draft(postgres_engine, kind=kind)
    barrier = threading.Barrier(2)
    original_find = operations._find_operation

    def synchronize_initial_miss(conn, *, actor_id, operation_key):
        operation = original_find(
            conn, actor_id=actor_id, operation_key=operation_key
        )
        if operation_key == f"{kind}-concurrent" and operation is None:
            barrier.wait(timeout=5)
        return operation

    monkeypatch.setattr(operations, "_find_operation", synchronize_initial_miss)
    results = []
    errors = []

    def mutate():
        try:
            with postgres_engine.begin() as conn:
                if kind == "update":
                    result = update_draft(
                        conn,
                        actor_id="user-1",
                        draft_id=draft["id"],
                        expected_revision=1,
                        operation_key="update-concurrent",
                        patch={"working_title": "Committed once"},
                    )
                else:
                    result = archive_draft(
                        conn,
                        actor_id="user-1",
                        draft_id=draft["id"],
                        expected_revision=1,
                        operation_key="archive-concurrent",
                    )
                results.append(result)
        except Exception as exc:  # pragma: no cover - asserted on PostgreSQL
            errors.append(exc)

    threads = [threading.Thread(target=mutate) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert errors == []
    assert len(results) == 2
    assert results[0] == results[1]
    with postgres_engine.begin() as conn:
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(
                schema.draft_operations.c.actor_user_id == "user-1",
                schema.draft_operations.c.operation_key == f"{kind}-concurrent",
            )
        ).scalar_one()
        stored = conn.execute(
            select(schema.production_drafts).where(
                schema.production_drafts.c.id == draft["id"]
            )
        ).one()

    assert operation_count == 1
    assert stored.revision == 2
    assert stored.status == ("archived" if kind == "archive" else "editable")
