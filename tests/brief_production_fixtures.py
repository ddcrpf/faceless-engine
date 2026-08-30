"""Fixtures for a real brief-started production driven through the tick loop."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tests.brief_production_helpers import start_draft, voice_response
from tests.brief_start_helpers import seed_startable_draft

pytest_plugins = ("tests.brief_start_fixtures",)


@pytest.fixture()
def brief_draft(tmp_path, monkeypatch, fake_llm, fake_storage):
    """A member, a ready channel, and one startable creator draft."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'task8.db'}")
    monkeypatch.setenv("BUDGET_DEFAULT_ITEM_CENTS", "5000")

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
    yield db, draft_id
    db.reset_engine()


@pytest.fixture()
def started_production(brief_draft):
    """One production started from a creator brief, ready for the writing queue."""
    db, draft_id = brief_draft
    return db, start_draft(db, draft_id), "channel-project-1"


@pytest.fixture()
def paid_transports(monkeypatch):
    """Fake every paid transport and record the order calls reach them."""
    monkeypatch.setenv("ELEVENLABS_API_KEY", "fake")
    monkeypatch.setenv("REPLICATE_API_KEY", "fake")
    monkeypatch.setenv("ENGINE_LIVE", "1")

    events: list[tuple[str, str]] = []

    from engine import production_authorization as authz

    real_authorize = authz.authorize_stage

    def spy(*args, **kwargs):
        stage = kwargs["stage"]
        result = real_authorize(*args, **kwargs)
        events.append(("authorized", stage))
        return result

    monkeypatch.setattr(authz, "authorize_stage", spy)

    def voice_post(url, **kwargs):
        events.append(("provider", "voice"))
        body = kwargs.get("json") or {}

        class Response:
            status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                return voice_response(body.get("text", ""))

        return Response()

    def image_generate(prompt, negative, seed):
        events.append(("provider", "image"))
        return b"fake-image-bytes"

    from engine import llm as llm_mod

    fake = llm_mod.default()
    real_complete = fake.complete

    def complete(prompt, **kwargs):
        events.append(("provider", "language"))
        return real_complete(prompt, **kwargs)

    monkeypatch.setattr(fake, "complete", complete)

    with (
        patch("engine.workers.voicing.requests.post", side_effect=voice_post),
        patch("engine.workers.visualizing._generate_image", side_effect=image_generate),
        patch("engine.workers.visualizing.renew_lease", lambda conn, claim: None),
    ):
        yield events
