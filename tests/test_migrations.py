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

    assert {
        "publication_attempts",
        "publication_resolution_events",
        "production_drafts",
        "production_draft_references",
        "draft_operations",
        "draft_cost_previews",
        "production_starts",
    } <= table_names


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

    table_names = set(inspect(migration_db).get_table_names())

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
    assert {
        "production_drafts",
        "production_draft_references",
        "draft_operations",
        "draft_cost_previews",
        "production_starts",
    } <= table_names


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


def _seed_profiles_era(engine, *, niche_configs=(), prompt_niches=(), example_niches=()):
    """A database at 9107a67db6c5: one project-bearing channel on hist-a.

    `niche_configs` are (niche_key, content_hash, config_json) snapshots, each
    pinned by a video. `prompt_niches` and `example_niches` name the niche_key of
    extra rows in the two tables 23d2b71ab1a9 rescopes.
    """
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO projects "
            "(id, display_name, platform, timezone, status, created_at, updated_at) "
            "VALUES ('proj-a', 'A', 'youtube', 'UTC', 'active', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO channels "
            "(id, display_name, niche_key, project_id, active, platform_accounts, "
            "enabled_platforms, created_at, status, timezone, weekly_target, cadence, "
            "storage_prefix, updated_at) VALUES "
            "('ch-a', 'A', 'hist-a', 'proj-a', 1, '{}', '[\"youtube\"]', "
            "CURRENT_TIMESTAMP, 'ready', 'UTC', 7, '{}', 'channels/ch-a', "
            "CURRENT_TIMESTAMP)"
        ))
        for i, (niche_key, content_hash, config_json) in enumerate(niche_configs, start=1):
            conn.execute(
                text(
                    "INSERT INTO niche_config_versions "
                    "(id, niche_key, content_hash, config, first_seen_at) "
                    "VALUES (:i, :n, :h, :c, CURRENT_TIMESTAMP)"
                ),
                {"i": i, "n": niche_key, "h": content_hash, "c": config_json},
            )
            conn.execute(
                text(
                    "INSERT INTO topics "
                    "(id, channel_id, batch_id, title, angle, form_key, cost_cents, "
                    "created_at) VALUES "
                    "(:t, 'ch-a', 'b1', 'T', 'A', 'ledger', 0, CURRENT_TIMESTAMP)"
                ),
                {"t": f"t{i}"},
            )
            conn.execute(
                text(
                    "INSERT INTO videos "
                    "(id, channel_id, topic_id, state, form_key, attempts, cost_cents, "
                    "niche_config_version_id, created_at, updated_at) VALUES "
                    "(:v, 'ch-a', :t, 'published', 'ledger', 0, 0, :i, "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"v": f"v{i}", "t": f"t{i}", "i": i},
            )
        for i, niche_key in enumerate(prompt_niches, start=1):
            conn.execute(
                text(
                    "INSERT INTO prompt_versions "
                    "(id, niche_key, kind, content_hash, body, created_at) VALUES "
                    "(:i, :n, 'script', :h, :b, CURRENT_TIMESTAMP)"
                ),
                {"i": i, "n": niche_key, "h": f"ph{i}", "b": f"prompt body {i}"},
            )
        for i, niche_key in enumerate(example_niches, start=1):
            conn.execute(
                text(
                    "INSERT INTO script_examples "
                    "(id, niche_key, form_key, body, source, weight, active, created_at) "
                    "VALUES (:i, :n, 'ledger', :b, 'seed', 1.0, 1, CURRENT_TIMESTAMP)"
                ),
                {"i": i, "n": niche_key, "b": f"example body {i}"},
            )


def test_scoping_migration_aborts_rather_than_delete_prompt_versions(migration_db):
    """prompt_versions.id is FK-referenced from topics, script_versions and
    instagram_comments. Deleting an unattributable row orphans published work."""
    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(migration_db, prompt_niches=("hist-a", "retired-niche"))

    with pytest.raises(RuntimeError, match=r"1 prompt_versions row\(s\) have no project_id"):
        command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        bodies = conn.execute(
            text("SELECT body FROM prompt_versions ORDER BY id")
        ).scalars().all()
    assert bodies == ["prompt body 1", "prompt body 2"], "nothing was deleted"
    # The abort must land before any DDL: pysqlite does not open a transaction
    # for ALTER TABLE, so a half-applied column would make the operator's re-run
    # die on "duplicate column name" instead of on the real problem.
    columns = {c["name"] for c in inspect(migration_db).get_columns("prompt_versions")}
    assert "project_id" not in columns


def test_scoping_migration_aborts_rather_than_empty_the_few_shot_pool(migration_db):
    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(migration_db, example_niches=("hist-a", "retired-niche"))

    with pytest.raises(RuntimeError, match=r"1 script_examples row\(s\) have no project_id"):
        command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        bodies = conn.execute(
            text("SELECT body FROM script_examples ORDER BY id")
        ).scalars().all()
    assert "example body 2" in bodies, "the unattributable example survived"
    columns = {c["name"] for c in inspect(migration_db).get_columns("script_examples")}
    assert "project_id" not in columns, "the abort landed before any DDL"


def test_scoping_migration_attributes_every_row_it_can(migration_db):
    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(
        migration_db, prompt_niches=("hist-a",), example_niches=("hist-a", "hist-a")
    )

    command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        prompts = conn.execute(
            text("SELECT id, project_id, body FROM prompt_versions ORDER BY id")
        ).mappings().all()
        examples = conn.execute(
            text("SELECT id, project_id, body FROM script_examples ORDER BY id")
        ).mappings().all()

    assert [(r["id"], r["project_id"]) for r in prompts] == [(1, "proj-a")]
    assert [(r["id"], r["project_id"], r["body"]) for r in examples] == [
        (1, "proj-a", "example body 1"),
        (2, "proj-a", "example body 2"),
    ]


def test_scoping_downgrade_aborts_rather_than_delete_a_row_it_cannot_map_back(
    migration_db,
):
    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(migration_db, prompt_niches=("hist-a",))
    command.upgrade(_config(), "head")
    with migration_db.begin() as conn:
        # A project with no channel: the downgrade has no niche_key to restore.
        conn.execute(text(
            "INSERT INTO projects "
            "(id, display_name, platform, timezone, status, created_at, updated_at) "
            "VALUES ('proj-orphan', 'Orphan', 'youtube', 'UTC', 'active', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO prompt_versions "
            "(id, project_id, kind, content_hash, body, created_at) VALUES "
            "(99, 'proj-orphan', 'script', 'orphan', 'orphan body', CURRENT_TIMESTAMP)"
        ))

    with pytest.raises(RuntimeError, match=r"1 prompt_versions row\(s\) have no niche_key"):
        command.downgrade(_config(), "9107a67db6c5")

    with migration_db.connect() as conn:
        bodies = conn.execute(
            text("SELECT body FROM prompt_versions ORDER BY id")
        ).scalars().all()
    assert "orphan body" in bodies
    columns = {c["name"] for c in inspect(migration_db).get_columns("prompt_versions")}
    assert "niche_key" not in columns, "the abort landed before any DDL"


def test_scoping_downgrade_restores_niche_key_when_every_row_maps_back(migration_db):
    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(
        migration_db, prompt_niches=("hist-a",), example_niches=("hist-a",)
    )
    command.upgrade(_config(), "head")

    command.downgrade(_config(), "9107a67db6c5")

    with migration_db.connect() as conn:
        prompts = conn.execute(
            text("SELECT niche_key, body FROM prompt_versions ORDER BY id")
        ).mappings().all()
        examples = conn.execute(
            text("SELECT niche_key, body FROM script_examples ORDER BY id")
        ).mappings().all()
    assert [(r["niche_key"], r["body"]) for r in prompts] == [("hist-a", "prompt body 1")]
    assert [(r["niche_key"], r["body"]) for r in examples] == [("hist-a", "example body 1")]


def _golden_config(**over) -> str:
    import json

    cfg = json.loads(
        (ROOT / "tests" / "fixtures" / "history_animation_golden.json")
        .read_text(encoding="utf-8")
    )
    cfg.update({"niche_key": "hist-a", "display_name": "A"})
    cfg.update(over)
    return json.dumps(cfg)


def test_repoint_migration_dedupes_configs_shared_across_niches(migration_db):
    """The old constraint was UNIQUE(niche_key, content_hash); effective_configs
    is unique on content_hash alone, so a straight copy raised IntegrityError."""
    command.upgrade(_config(), "9107a67db6c5")
    shared = _golden_config()
    _seed_profiles_era(migration_db, niche_configs=[
        ("hist-a", "samehash", shared),
        ("hist-b", "samehash", shared),
    ])

    command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        configs = conn.execute(
            text("SELECT id, content_hash FROM effective_configs")
        ).mappings().all()
        pins = conn.execute(
            text("SELECT id, effective_config_id FROM videos ORDER BY id")
        ).mappings().all()

    assert [r["content_hash"] for r in configs] == ["samehash"]
    only = configs[0]["id"]
    assert [(r["id"], r["effective_config_id"]) for r in pins] == [
        ("v1", only), ("v2", only)
    ]


def test_repoint_migration_bootstraps_the_workspace_profile(migration_db):
    """Between `alembic upgrade head` and a manual YAML import there was no
    workspace profile, so resolve_for_channel raised, GET /api/videos 500d and
    every worker burned a retry attempt on every claimable video."""
    from engine import profiles

    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(migration_db, niche_configs=[("hist-a", "h1", _golden_config())])

    command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        profile = conn.execute(text(
            "SELECT p.scope, p.scope_ref, v.version_no, v.note FROM creative_profiles p "
            "JOIN creative_profile_versions v ON v.id = p.active_version_id"
        )).mappings().one()

    assert (profile["scope"], profile["scope_ref"], profile["version_no"]) == (
        "workspace", "", 1
    )
    assert "bootstrapped" in profile["note"]

    db.reset_engine()
    cfg = profiles.resolve_for_channel("ch-a")
    assert cfg.project_id == "proj-a"
    assert "niche_key" not in cfg.raw, "identity keys belong on the project row"
    assert len(cfg.forms) >= 3


def test_repoint_migration_leaves_an_existing_workspace_profile_alone(migration_db):
    command.upgrade(_config(), "9107a67db6c5")
    _seed_profiles_era(migration_db, niche_configs=[("hist-a", "h1", _golden_config())])
    with migration_db.begin() as conn:
        conn.execute(text(
            "INSERT INTO creative_profiles "
            "(id, scope, scope_ref, active_version_id, created_at, updated_at) VALUES "
            "('cp_existing', 'workspace', '', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ))
        conn.execute(text(
            "INSERT INTO creative_profile_versions "
            "(id, profile_id, version_no, groups, content_hash, note, created_at) VALUES "
            "(1, 'cp_existing', 1, '{}', 'hand', 'hand made', CURRENT_TIMESTAMP)"
        ))

    command.upgrade(_config(), "head")

    with migration_db.connect() as conn:
        ids = conn.execute(
            text("SELECT id FROM creative_profiles ORDER BY id")
        ).scalars().all()
        notes = conn.execute(
            text("SELECT note FROM creative_profile_versions ORDER BY id")
        ).scalars().all()
    assert ids == ["cp_existing"]
    assert notes == ["hand made"]


def test_stream_migration_turns_off_streams_with_no_production_path(migration_db):
    """Projects were seeded with every stream on, including inert ones.

    Publishing resolves its destination from channels.enabled_platforms[0] and
    ignores the stream key, so long-form and the non-Reel Instagram surfaces
    were destinations a creator could switch on and never receive anything from.
    """
    command.upgrade(_config(), "a651319ce5ea")
    with migration_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projects "
                "(id, display_name, platform, timezone, status, created_at, updated_at) "
                "VALUES ('p1', 'Shorts', 'youtube', 'UTC', 'active', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        for index, key in enumerate(("youtube_short", "youtube_longform")):
            conn.execute(
                text(
                    "INSERT INTO project_streams "
                    "(id, project_id, key, enabled, settings, created_at, updated_at) "
                    f"VALUES ('s{index}', 'p1', '{key}', 1, '{{}}', "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )

    command.upgrade(_config(), "head")

    with migration_db.begin() as conn:
        rows = dict(
            conn.execute(text("SELECT key, enabled FROM project_streams")).all()
        )
    assert rows == {"youtube_short": 1, "youtube_longform": 0}
