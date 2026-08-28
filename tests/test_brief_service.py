from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.sql import text


def _seed_project(conn, *, project_id: str = "project-1", actor_id: str = "user-1") -> None:
    from engine import schema

    if conn.execute(
        select(schema.users.c.id).where(schema.users.c.id == actor_id)
    ).first() is None:
        conn.execute(
            schema.users.insert().values(
                id=actor_id,
                email=f"{actor_id}@example.com",
                display_name=actor_id,
            )
        )
    conn.execute(
        schema.projects.insert().values(
            id=project_id,
            display_name=project_id,
            platform="youtube",
            timezone="UTC",
            status="active",
        )
    )
    conn.execute(
        schema.project_members.insert().values(
            id=f"member-{project_id}-{actor_id}",
            project_id=project_id,
            user_id=actor_id,
        )
    )


def test_partial_draft_save_is_free_and_replay_safe(tmp_db):
    from engine import schema
    from engine.briefs.service import create_draft

    request = {"brief": {"core_idea": "नमक का इतिहास"}}
    with tmp_db.tx() as conn:
        _seed_project(conn)
        first = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request=request,
        )
        replay = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request=request,
        )
        draft_count = conn.execute(
            select(func.count()).select_from(schema.production_drafts)
        ).scalar_one()
        cost_count = conn.execute(
            select(func.count()).select_from(schema.cost_events)
        ).scalar_one()

    assert replay == first
    assert first["brief"] == request["brief"]
    assert first["revision"] == 1
    assert first["status"] == "editable"
    assert draft_count == 1
    assert cost_count == 0


def test_stale_revision_does_not_overwrite(tmp_db):
    from engine.briefs.operations import RevisionConflict
    from engine.briefs.service import create_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "एक विचार"}},
        )
        updated = update_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="edit-a",
            patch={"working_title": "A"},
        )
        replay = update_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="edit-a",
            patch={"working_title": "A"},
        )
        with pytest.raises(RevisionConflict) as exc:
            update_draft(
                conn,
                actor_id="user-1",
                draft_id=draft["id"],
                expected_revision=1,
                operation_key="edit-b",
                patch={"working_title": "B"},
            )

    assert updated["revision"] == 2
    assert replay == updated
    assert exc.value.latest["revision"] == 2
    assert exc.value.latest["working_title"] == "A"


def test_archive_is_non_destructive_and_makes_the_draft_immutable(tmp_db):
    from engine import schema
    from engine.briefs.operations import DraftImmutable
    from engine.briefs.service import archive_draft, create_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "एक विचार"}},
        )
        archived = archive_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="archive-1",
        )
        replay = archive_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="archive-1",
        )
        with pytest.raises(DraftImmutable):
            update_draft(
                conn,
                actor_id="user-1",
                draft_id=draft["id"],
                expected_revision=2,
                operation_key="edit-archived",
                patch={"working_title": "No"},
            )
        draft_count = conn.execute(
            select(func.count()).select_from(schema.production_drafts)
        ).scalar_one()

    assert archived == replay
    assert archived["status"] == "archived"
    assert archived["revision"] == 2
    assert draft_count == 1


def test_duplicate_copies_creator_inputs_and_references_without_authorization(tmp_db):
    from engine import schema
    from engine.briefs.service import archive_draft, create_draft, duplicate_draft

    request = {
        "working_title": "नमक",
        "stream_key": "youtube_short",
        "brief": {"core_idea": "नमक का इतिहास"},
        "profile_override": {"production": {"hook_enabled": False}},
        "approval_override": {"script": "human"},
        "max_authorized_cost_cents": 500,
    }
    with tmp_db.tx() as conn:
        _seed_project(conn)
        _seed_project(conn, project_id="project-2")
        source = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request=request,
        )
        conn.execute(
            schema.production_draft_references.insert().values(
                id="reference-1",
                draft_id=source["id"],
                source_kind="description",
                source_value="Use the pacing only",
                display_name="Pacing",
                intended_use="inspiration_only",
                rights_status="creator_declared",
                attribution="Creator note",
                restrictions="Do not publish the source",
            )
        )
        conn.execute(
            schema.draft_cost_previews.insert().values(
                id="preview-1",
                draft_id=source["id"],
                draft_revision=1,
                fingerprint="source-preview",
                low_cents=1,
                likely_cents=2,
                high_cents=3,
                stage_breakdown=[],
                assumptions=[],
                unpriced_stages=[],
                currency="USD",
                budget_snapshot={},
            )
        )
        archive_draft(
            conn,
            actor_id="user-1",
            draft_id=source["id"],
            expected_revision=1,
            operation_key="archive-1",
        )
        duplicate = duplicate_draft(
            conn,
            actor_id="user-1",
            draft_id=source["id"],
            target_project_id="project-2",
            operation_key="duplicate-1",
        )
        replay = duplicate_draft(
            conn,
            actor_id="user-1",
            draft_id=source["id"],
            target_project_id="project-2",
            operation_key="duplicate-1",
        )
        references = conn.execute(
            select(schema.production_draft_references).where(
                schema.production_draft_references.c.draft_id == duplicate["id"]
            )
        ).all()
        preview_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_cost_previews)
            .where(schema.draft_cost_previews.c.draft_id == duplicate["id"])
        ).scalar_one()
        duplicate_creator = conn.execute(
            select(schema.production_drafts.c.created_by_user_id).where(
                schema.production_drafts.c.id == duplicate["id"]
            )
        ).scalar_one()

    assert duplicate["project_id"] == "project-2"
    assert replay == duplicate
    assert duplicate["revision"] == 1
    assert duplicate["status"] == "editable"
    assert duplicate["working_title"] == request["working_title"]
    assert duplicate["brief"] == request["brief"]
    assert duplicate["profile_override"] == request["profile_override"]
    assert duplicate["approval_override"] == request["approval_override"]
    assert duplicate["max_authorized_cost_cents"] is None
    assert len(references) == 1
    assert references[0].id != "reference-1"
    assert references[0].source_value == "Use the pacing only"
    assert preview_count == 0
    assert duplicate_creator == "user-1"


def test_operation_key_is_scoped_to_actor_and_replays_only_that_actors_result(tmp_db):
    from engine import schema
    from engine.briefs.service import create_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        conn.execute(
            schema.users.insert().values(
                id="user-2", email="user-2@example.com", display_name="user-2"
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="member-project-1-user-2",
                project_id="project-1",
                user_id="user-2",
            )
        )
        first_actor = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="shared-key",
            request={"brief": {"core_idea": "First actor"}},
        )
        second_actor = create_draft(
            conn,
            actor_id="user-2",
            project_id="project-1",
            operation_key="shared-key",
            request={"brief": {"core_idea": "Second actor"}},
        )
        first_replay = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="shared-key",
            request={"brief": {"core_idea": "First actor"}},
        )
        second_replay = create_draft(
            conn,
            actor_id="user-2",
            project_id="project-1",
            operation_key="shared-key",
            request={"brief": {"core_idea": "Second actor"}},
        )
        draft_count = conn.execute(
            select(func.count()).select_from(schema.production_drafts)
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count()).select_from(schema.draft_operations)
        ).scalar_one()

    assert first_actor["id"] != second_actor["id"]
    assert first_replay == first_actor
    assert second_replay == second_actor
    assert draft_count == 2
    assert operation_count == 2


def test_operation_key_replay_requires_the_same_canonical_request_identity(tmp_db):
    from engine.briefs.operations import OperationConflict
    from engine.briefs.service import create_draft

    request = {
        "working_title": "Salt",
        "brief": {"core_idea": "History", "key_points": ["trade", "tax"]},
    }
    reordered = {
        "brief": {"key_points": ["trade", "tax"], "core_idea": "History"},
        "working_title": "Salt",
    }
    with tmp_db.tx() as conn:
        _seed_project(conn)
        first = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request=request,
        )
        replay = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request=reordered,
        )
        with pytest.raises(OperationConflict):
            create_draft(
                conn,
                actor_id="user-1",
                project_id="project-1",
                operation_key="create-1",
                request={**request, "working_title": "Pepper"},
            )

    assert replay == first


def test_operation_key_cannot_be_rebound_to_project_kind_draft_or_revision(tmp_db):
    from engine.briefs.operations import OperationConflict
    from engine.briefs.service import archive_draft, create_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        _seed_project(conn, project_id="project-2")
        first = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "One"}},
        )
        second = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-2",
            request={"brief": {"core_idea": "Two"}},
        )
        with pytest.raises(OperationConflict):
            create_draft(
                conn,
                actor_id="user-1",
                project_id="project-2",
                operation_key="create-1",
                request={"brief": {"core_idea": "One"}},
            )
        update_draft(
            conn,
            actor_id="user-1",
            draft_id=first["id"],
            expected_revision=1,
            operation_key="edit-1",
            patch={"working_title": "First"},
        )
        with pytest.raises(OperationConflict):
            update_draft(
                conn,
                actor_id="user-1",
                draft_id=first["id"],
                expected_revision=2,
                operation_key="edit-1",
                patch={"working_title": "First"},
            )
        with pytest.raises(OperationConflict):
            update_draft(
                conn,
                actor_id="user-1",
                draft_id=second["id"],
                expected_revision=1,
                operation_key="edit-1",
                patch={"working_title": "First"},
            )
        with pytest.raises(OperationConflict):
            archive_draft(
                conn,
                actor_id="user-1",
                draft_id=first["id"],
                expected_revision=1,
                operation_key="edit-1",
            )


def test_non_member_cannot_discover_or_duplicate_a_draft(tmp_db):
    from engine import schema
    from engine.briefs.operations import DraftNotFound
    from engine.briefs.service import create_draft, duplicate_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        _seed_project(conn, project_id="project-2", actor_id="user-2")
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Private"}},
        )
        with pytest.raises(DraftNotFound):
            update_draft(
                conn,
                actor_id="user-2",
                draft_id=draft["id"],
                expected_revision=1,
                operation_key="steal-edit",
                patch={"working_title": "Stolen"},
            )
        with pytest.raises(DraftNotFound):
            duplicate_draft(
                conn,
                actor_id="user-2",
                draft_id=draft["id"],
                target_project_id="project-2",
                operation_key="steal-copy",
            )
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.actor_user_id == "user-2")
        ).scalar_one()

    assert operation_count == 0


def test_duplicate_requires_target_membership_without_revealing_source(tmp_db):
    from engine import schema
    from engine.briefs.operations import DraftNotFound
    from engine.briefs.service import create_draft, duplicate_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        _seed_project(conn, project_id="project-2", actor_id="user-2")
        source = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Private"}},
        )
        with pytest.raises(DraftNotFound, match="unavailable"):
            duplicate_draft(
                conn,
                actor_id="user-1",
                draft_id=source["id"],
                target_project_id="project-2",
                operation_key="copy-without-membership",
            )
        draft_count = conn.execute(
            select(func.count()).select_from(schema.production_drafts)
        ).scalar_one()

    assert draft_count == 1


def test_started_draft_is_immutable_but_can_be_duplicated(tmp_db):
    from engine import schema
    from engine.briefs.operations import DraftImmutable
    from engine.briefs.service import (
        archive_draft,
        create_draft,
        duplicate_draft,
        update_draft,
    )

    with tmp_db.tx() as conn:
        _seed_project(conn)
        _seed_project(conn, project_id="project-2")
        source = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Started"}},
        )
        conn.execute(
            schema.production_drafts.update()
            .where(schema.production_drafts.c.id == source["id"])
            .values(status="started")
        )
        with pytest.raises(DraftImmutable):
            update_draft(
                conn,
                actor_id="user-1",
                draft_id=source["id"],
                expected_revision=1,
                operation_key="edit-started",
                patch={"working_title": "No"},
            )
        with pytest.raises(DraftImmutable):
            archive_draft(
                conn,
                actor_id="user-1",
                draft_id=source["id"],
                expected_revision=1,
                operation_key="archive-started",
            )
        duplicate = duplicate_draft(
            conn,
            actor_id="user-1",
            draft_id=source["id"],
            target_project_id="project-2",
            operation_key="copy-started",
        )

    assert duplicate["status"] == "editable"
    assert duplicate["revision"] == 1


def test_failed_operation_rolls_back_both_mutation_and_operation_record(tmp_db):
    from engine import schema
    from engine.briefs.operations import OperationConflict
    from engine.briefs.service import create_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        conn.execute(
            text(
                "CREATE TRIGGER refuse_draft_operations "
                "BEFORE INSERT ON draft_operations "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )
        with pytest.raises(OperationConflict):
            create_draft(
                conn,
                actor_id="user-1",
                project_id="project-1",
                operation_key="create-refused",
                request={"brief": {"core_idea": "Must roll back"}},
            )
        draft_count = conn.execute(
            select(func.count()).select_from(schema.production_drafts)
        ).scalar_one()
        operation_count = conn.execute(
            select(func.count()).select_from(schema.draft_operations)
        ).scalar_one()

    assert draft_count == 0
    assert operation_count == 0


def test_database_revision_predicate_rejects_a_stale_second_connection(tmp_db):
    from engine.briefs.operations import RevisionConflict
    from engine.briefs.service import create_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Concurrent"}},
        )

    with tmp_db.engine().begin() as first_conn:
        first = update_draft(
            first_conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="edit-first",
            patch={"working_title": "First writer"},
        )
    with tmp_db.engine().begin() as second_conn:
        with pytest.raises(RevisionConflict) as exc:
            update_draft(
                second_conn,
                actor_id="user-1",
                draft_id=draft["id"],
                expected_revision=1,
                operation_key="edit-second",
                patch={"working_title": "Second writer"},
            )

    assert first["revision"] == 2
    assert exc.value.latest["revision"] == 2
    assert exc.value.latest["working_title"] == "First writer"


def test_identical_update_replays_when_operation_appears_after_initial_lookup(
    tmp_db, monkeypatch
):
    from engine import schema
    from engine.briefs import operations
    from engine.briefs.service import create_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Concurrent retry"}},
        )
        first = update_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="edit-concurrent",
            patch={"working_title": "Committed"},
        )
        original_find = operations._find_operation
        lookups = 0

        def miss_once(conn, *, actor_id, operation_key):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                return None
            return original_find(
                conn, actor_id=actor_id, operation_key=operation_key
            )

        monkeypatch.setattr(operations, "_find_operation", miss_once)
        replay = update_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="edit-concurrent",
            patch={"working_title": "Committed"},
        )
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.operation_key == "edit-concurrent")
        ).scalar_one()

    assert lookups == 2
    assert replay == first
    assert replay["revision"] == 2
    assert operation_count == 1


def test_identical_archive_replays_when_operation_appears_after_initial_lookup(
    tmp_db, monkeypatch
):
    from engine import schema
    from engine.briefs import operations
    from engine.briefs.service import archive_draft, create_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Concurrent archive"}},
        )
        first = archive_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="archive-concurrent",
        )
        original_find = operations._find_operation
        lookups = 0

        def miss_once(conn, *, actor_id, operation_key):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                return None
            return original_find(
                conn, actor_id=actor_id, operation_key=operation_key
            )

        monkeypatch.setattr(operations, "_find_operation", miss_once)
        replay = archive_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="archive-concurrent",
        )
        operation_count = conn.execute(
            select(func.count())
            .select_from(schema.draft_operations)
            .where(schema.draft_operations.c.operation_key == "archive-concurrent")
        ).scalar_one()

    assert lookups == 2
    assert replay == first
    assert replay["status"] == "archived"
    assert operation_count == 1


def test_concurrent_same_key_with_different_update_body_conflicts(tmp_db, monkeypatch):
    from engine.briefs import operations
    from engine.briefs.operations import OperationConflict
    from engine.briefs.service import create_draft, update_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        draft = create_draft(
            conn,
            actor_id="user-1",
            project_id="project-1",
            operation_key="create-1",
            request={"brief": {"core_idea": "Concurrent conflict"}},
        )
        update_draft(
            conn,
            actor_id="user-1",
            draft_id=draft["id"],
            expected_revision=1,
            operation_key="edit-concurrent",
            patch={"working_title": "Winner"},
        )
        original_find = operations._find_operation
        lookups = 0

        def miss_once(conn, *, actor_id, operation_key):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                return None
            return original_find(
                conn, actor_id=actor_id, operation_key=operation_key
            )

        monkeypatch.setattr(operations, "_find_operation", miss_once)
        with pytest.raises(OperationConflict):
            update_draft(
                conn,
                actor_id="user-1",
                draft_id=draft["id"],
                expected_revision=1,
                operation_key="edit-concurrent",
                patch={"working_title": "Loser"},
            )

    assert lookups == 2


def test_canonical_identity_rejects_non_json_sequences_that_would_alias(tmp_db):
    from engine.briefs.operations import OperationConflict
    from engine.briefs.service import create_draft

    with tmp_db.tx() as conn:
        _seed_project(conn)
        with pytest.raises(OperationConflict):
            create_draft(
                conn,
                actor_id="user-1",
                project_id="project-1",
                operation_key="tuple-body",
                request={"brief": {"key_points": ("one", "two")}},
            )


def test_service_boundary_sanitizes_internal_request_failures(tmp_db):
    from engine.briefs.operations import OperationConflict
    from engine.briefs.service import create_draft

    cyclic: dict = {}
    cyclic["self"] = cyclic
    with tmp_db.tx() as conn:
        _seed_project(conn)
        with pytest.raises(OperationConflict, match="invalid"):
            create_draft(
                conn,
                actor_id="user-1",
                project_id="project-1",
                operation_key="cyclic-body",
                request={"brief": cyclic},
            )
