from __future__ import annotations

import pytest

from tests.brief_start_helpers import priced_stage_bounds, seed_startable_draft


@pytest.fixture()
def start_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'start.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from fastapi.testclient import TestClient

    from engine import db, schema

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.users.insert().values(
                id="dev-user", email="dev@localhost", display_name="Developer"
            )
        )
        draft_id = seed_startable_draft(conn)

    from api.app import app

    with TestClient(app) as client:
        yield client, db, draft_id
    db.reset_engine()


@pytest.fixture()
def priced_start_client(start_client, monkeypatch):
    client, db, draft_id = start_client

    from engine import schema
    from engine.briefs import preview as preview_module

    monkeypatch.setattr(preview_module, "estimate_stage_bounds", priced_stage_bounds)
    with db.tx() as conn:
        conn.execute(
            schema.draft_cost_previews.delete().where(
                schema.draft_cost_previews.c.draft_id == draft_id
            )
        )
        preview = preview_module.preview_draft(conn, actor_id="dev-user", draft_id=draft_id)
    assert preview.unpriced_stages == []
    return client, db, draft_id, preview
