from __future__ import annotations


def _two_projects_one_niche(conn):
    """Seed both projects. project_id carries an FK, so the rows must exist."""
    from engine import schema

    for project_id, channel_id in (("proj-a", "ch-a"), ("proj-b", "ch-b")):
        conn.execute(schema.projects.insert().values(
            id=project_id, display_name=project_id, platform="youtube",
            timezone="UTC", status="active",
        ))
        conn.execute(schema.channels.insert().values(
            id=channel_id, display_name=channel_id, niche_key="history-animation",
            project_id=project_id, platform_accounts={}, status="ready",
        ))


def test_prompt_versions_are_scoped_per_project(tmp_db):
    from engine import prompts
    from engine.db import tx

    with tx() as conn:
        _two_projects_one_niche(conn)

    a = prompts.register("proj-a", "script", "identical body")
    b = prompts.register("proj-b", "script", "identical body")
    assert a != b


def test_registering_the_same_body_twice_in_one_project_is_idempotent(tmp_db):
    from engine import prompts
    from engine.db import tx

    with tx() as conn:
        _two_projects_one_niche(conn)

    assert prompts.register("proj-a", "script", "body") == prompts.register(
        "proj-a", "script", "body"
    )


def test_sample_examples_only_sees_its_own_project(tmp_db):
    from engine import schema
    from engine.db import tx
    from engine.profiles import selection

    with tx() as conn:
        _two_projects_one_niche(conn)
        conn.execute(schema.script_examples.insert().values(
            project_id="proj-a", form_key="object_as_lens", body="A's example",
            source="seed",
        ))
        conn.execute(schema.script_examples.insert().values(
            project_id="proj-b", form_key="object_as_lens", body="B's example",
            source="seed",
        ))

    got = selection.sample_examples("proj-a", "object_as_lens", k=5)
    assert [body for _, body in got] == ["A's example"]


def test_sample_examples_returns_nothing_for_an_empty_pool(tmp_db):
    from engine.profiles import selection

    assert selection.sample_examples("proj-empty", "object_as_lens", k=3) == []
