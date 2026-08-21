from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from engine import cli, db

ROOT = Path(__file__).resolve().parents[1]


def _config() -> Config:
    return Config(ROOT / "alembic.ini")


@pytest.fixture()
def migration_db(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    db.reset_engine()
    engine = create_engine(database_url)
    yield engine
    engine.dispose()
    db.reset_engine()


def _seed_legacy_publications(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO channels "
                "(id, display_name, niche_key, active, platform_accounts, created_at, "
                "status, timezone, weekly_target, cadence, storage_prefix, updated_at) "
                "VALUES "
                "('ch1', 'One', 'history-animation', 1, '{}', CURRENT_TIMESTAMP, "
                "'ready', 'UTC', 7, '{}', 'channels/ch1', CURRENT_TIMESTAMP), "
                "('ch2', 'Two', 'history-animation-2', 1, '{}', CURRENT_TIMESTAMP, "
                "'ready', 'UTC', 7, '{}', 'channels/ch2', CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO topics "
                "(id, channel_id, batch_id, title, angle, form_key, cost_cents, created_at) "
                "VALUES "
                "('t1', 'ch1', 'b1', 'One', 'One', 'ledger', 0, CURRENT_TIMESTAMP), "
                "('t2', 'ch2', 'b2', 'Two', 'Two', 'ledger', 0, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO videos "
                "(id, channel_id, topic_id, state, form_key, attempts, cost_cents, "
                "created_at, updated_at) VALUES "
                "('v1', 'ch1', 't1', 'published', 'ledger', 0, 0, "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                "('v2', 'ch2', 't2', 'publishing', 'ledger', 0, 0, "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO publications "
                "(video_id, platform, state, ai_disclosure_set) VALUES "
                "('v1', 'youtube', 'live', 1), "
                "('v2', 'youtube', 'failed', 1)"
            )
        )


def test_publication_migration_backfills_channels_and_operations(migration_db):
    command.upgrade(_config(), "c4a92e7f63b0")
    _seed_legacy_publications(migration_db)

    command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        channels = conn.execute(
            text("SELECT enabled_platforms FROM channels ORDER BY id")
        ).scalars().all()
        publications = conn.execute(
            text(
                "SELECT channel_id, operation_id, operation_marker, state "
                "FROM publications ORDER BY video_id"
            )
        ).mappings().all()

    assert channels == ['["youtube"]', '["youtube"]']
    assert [row["channel_id"] for row in publications] == ["ch1", "ch2"]
    assert [row["state"] for row in publications] == ["live", "failed"]
    assert len({row["operation_id"] for row in publications}) == 2
    assert all(
        row["operation_marker"] == f"faceless-engine-op:{row['operation_id']}"
        for row in publications
    )


def test_publication_migration_creates_attempt_and_resolution_tables(migration_db):
    command.upgrade(_config(), "head")

    table_names = set(inspect(migration_db).get_table_names())

    assert {"publication_attempts", "publication_resolution_events"} <= table_names


def test_publication_migration_refuses_unsafe_downgrade(migration_db):
    command.upgrade(_config(), "head")
    with migration_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO channels "
                "(id, display_name, niche_key, active, platform_accounts, enabled_platforms, "
                "created_at, status, timezone, weekly_target, cadence, storage_prefix, updated_at) "
                "VALUES ('ch1', 'One', 'history-animation', 1, '{}', '[\"youtube\"]', "
                "CURRENT_TIMESTAMP, 'ready', 'UTC', 7, '{}', 'channels/ch1', CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO topics "
                "(id, channel_id, batch_id, title, angle, form_key, cost_cents, created_at) "
                "VALUES ('t1', 'ch1', 'b1', 'One', 'One', 'ledger', 0, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO videos "
                "(id, channel_id, topic_id, state, form_key, attempts, cost_cents, "
                "created_at, updated_at) VALUES "
                "('v1', 'ch1', 't1', 'publishing', 'ledger', 0, 0, "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO publications "
                "(channel_id, video_id, platform, operation_id, operation_marker, state, "
                "attempt_count, quota_units_estimated, updated_at, ai_disclosure_set) "
                "VALUES ('ch1', 'v1', 'youtube', 'op1', 'faceless-engine-op:op1', "
                "'reconciliation_required', 0, 0, CURRENT_TIMESTAMP, 1)"
            )
        )

    with pytest.raises(RuntimeError, match="unresolved publication operations"):
        command.downgrade(_config(), "c4a92e7f63b0")


def test_publication_migration_clean_downgrade_removes_operation_schema(migration_db):
    command.upgrade(_config(), "head")

    command.downgrade(_config(), "c4a92e7f63b0")

    table_names = set(inspect(migration_db).get_table_names())
    publication_columns = {
        column["name"] for column in inspect(migration_db).get_columns("publications")
    }
    channel_columns = {
        column["name"] for column in inspect(migration_db).get_columns("channels")
    }
    assert "publication_attempts" not in table_names
    assert "publication_resolution_events" not in table_names
    assert "operation_id" not in publication_columns
    assert "enabled_platforms" not in channel_columns


def _seed_legacy_channels(engine) -> None:
    """Two channels at the pre-project revision, one of them with production history."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO channels "
                "(id, display_name, niche_key, active, platform_accounts, enabled_platforms, "
                "created_at, status, timezone, weekly_target, cadence, monthly_budget_cents, "
                "storage_prefix, updated_at) VALUES "
                "('ch1', 'History, Animated', 'history-animation', 1, '{}', '[\"youtube\"]', "
                "CURRENT_TIMESTAMP, 'ready', 'Asia/Kolkata', 7, '{}', 5000, "
                "'channels/ch1', CURRENT_TIMESTAMP), "
                "('ch2', 'Cosmos', 'history-animation', 1, '{}', '[\"youtube\"]', "
                "CURRENT_TIMESTAMP, 'ready', 'UTC', 7, '{}', NULL, "
                "'channels/ch2', CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO topics "
                "(id, channel_id, batch_id, title, angle, form_key, cost_cents, created_at) "
                "VALUES ('t1', 'ch1', 'b1', 'One', 'One', 'ledger', 0, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO videos "
                "(id, channel_id, topic_id, state, form_key, attempts, cost_cents, "
                "created_at, updated_at) VALUES "
                "('v1', 'ch1', 't1', 'published', 'ledger', 0, 0, "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO script_versions "
                "(video_id, n, source, body, cost_cents, created_at) VALUES "
                "('v1', 1, 'ai_draft', 'the original draft', 0, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO publications "
                "(channel_id, video_id, platform, operation_id, operation_marker, state, "
                "attempt_count, quota_units_estimated, updated_at, ai_disclosure_set) "
                "VALUES ('ch1', 'v1', 'youtube', 'op1', 'faceless-engine-op:op1', "
                "'live', 1, 1600, CURRENT_TIMESTAMP, 1)"
            )
        )


def test_private_beta_migration_creates_project_domain_tables(migration_db):
    command.upgrade(_config(), "head")

    table_names = set(inspect(migration_db).get_table_names())

    assert {
        "users",
        "projects",
        "project_members",
        "project_invitations",
        "project_streams",
        "project_connections",
        "auth_oauth_attempts",
        "audit_events",
    } <= table_names


def test_private_beta_migration_bridges_each_channel_to_one_project(migration_db):
    command.upgrade(_config(), "0122b688c35b")
    _seed_legacy_channels(migration_db)

    command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        channels = conn.execute(
            text("SELECT id, project_id FROM channels ORDER BY id")
        ).mappings().all()
        projects = conn.execute(
            text(
                "SELECT id, display_name, platform, timezone, monthly_budget_cents "
                "FROM projects ORDER BY display_name"
            )
        ).mappings().all()
        streams = conn.execute(
            text(
                "SELECT p.display_name, s.key, s.enabled FROM project_streams s "
                "JOIN projects p ON p.id = s.project_id ORDER BY p.display_name, s.key"
            )
        ).mappings().all()
        members = conn.execute(text("SELECT COUNT(*) FROM project_members")).scalar_one()

    assert [row["id"] for row in channels] == ["ch1", "ch2"]
    assert all(row["project_id"] for row in channels)
    assert len({row["project_id"] for row in channels}) == 2
    assert [row["display_name"] for row in projects] == ["Cosmos", "History, Animated"]
    assert {row["platform"] for row in projects} == {"youtube"}
    assert [row["timezone"] for row in projects] == ["UTC", "Asia/Kolkata"]
    assert [row["monthly_budget_cents"] for row in projects] == [None, 5000]
    assert [(row["display_name"], row["key"], bool(row["enabled"])) for row in streams] == [
        ("Cosmos", "youtube_longform", False),
        ("Cosmos", "youtube_short", True),
        ("History, Animated", "youtube_longform", False),
        ("History, Animated", "youtube_short", True),
    ]
    # Ownership comes from the controlled bootstrap command, never from a migration.
    assert members == 0


def test_private_beta_downgrade_keeps_channel_and_publication_history(migration_db):
    command.upgrade(_config(), "0122b688c35b")
    _seed_legacy_channels(migration_db)
    command.upgrade(_config(), "head")

    command.downgrade(_config(), "0122b688c35b")

    inspector = inspect(migration_db)
    table_names = set(inspector.get_table_names())
    channel_columns = {column["name"] for column in inspector.get_columns("channels")}
    with migration_db.connect() as conn:
        channels = conn.execute(text("SELECT id FROM channels ORDER BY id")).scalars().all()
        videos = conn.execute(text("SELECT id, state FROM videos")).mappings().all()
        scripts = conn.execute(text("SELECT body FROM script_versions")).scalars().all()
        publications = conn.execute(
            text("SELECT operation_id, state FROM publications")
        ).mappings().all()

    assert not (
        {"users", "projects", "project_members", "project_invitations", "project_streams",
         "project_connections", "auth_oauth_attempts", "audit_events"} & table_names
    )
    assert "project_id" not in channel_columns
    assert channels == ["ch1", "ch2"]
    assert [(row["id"], row["state"]) for row in videos] == [("v1", "published")]
    assert scripts == ["the original draft"]
    assert [(row["operation_id"], row["state"]) for row in publications] == [("op1", "live")]


def test_bootstrap_assigns_every_migrated_channel_project_to_an_owner(migration_db):
    command.upgrade(_config(), "0122b688c35b")
    _seed_legacy_channels(migration_db)
    command.upgrade(_config(), "head")

    assert cli.main(["private-beta-bootstrap-user", "--email", "owner@example.com",
                     "--display-name", "Owner"]) == 0
    assert cli.main(["private-beta-assign-legacy-projects",
                     "--email", "owner@example.com"]) == 0

    with migration_db.connect() as conn:
        unowned = conn.execute(
            text(
                "SELECT COUNT(*) FROM channels c "
                "LEFT JOIN project_members m ON m.project_id = c.project_id "
                "WHERE m.id IS NULL"
            )
        ).scalar_one()
        publications = conn.execute(
            text("SELECT operation_id, state FROM publications")
        ).mappings().all()
        scripts = conn.execute(text("SELECT body FROM script_versions")).scalars().all()

    assert unowned == 0
    assert [(row["operation_id"], row["state"]) for row in publications] == [("op1", "live")]
    assert scripts == ["the original draft"]
