from __future__ import annotations

import json

import pytest


def own_channel(conn, channel_id: str, *, user_id: str = "dev-user") -> str:
    """Bridge a directly-seeded channel to a project the given user owns.

    Tests that INSERT a channel row bypass the API's project creation, so
    without this the channel is ownerless and every project-scoped endpoint
    correctly answers 404.
    """
    from sqlalchemy import select

    from engine import schema

    project_id = f"project-{channel_id}"
    if conn.execute(
        select(schema.users.c.id).where(schema.users.c.id == user_id)
    ).first() is None:
        conn.execute(schema.users.insert().values(
            id=user_id, email=f"{user_id}@localhost", display_name=user_id,
        ))
    conn.execute(schema.projects.insert().values(
        id=project_id, display_name=channel_id, platform="youtube",
        timezone="UTC", status="active",
    ))
    conn.execute(schema.project_members.insert().values(
        id=f"member-{channel_id}", project_id=project_id, user_id=user_id,
    ))
    conn.execute(
        schema.channels.update()
        .where(schema.channels.c.id == channel_id)
        .values(project_id=project_id)
    )
    return project_id


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path/'t.db'}")
    from engine import db
    db.reset_engine()
    db.create_all()
    yield db
    db.reset_engine()


@pytest.fixture()
def channel(tmp_db):
    """A channel, its project, and an active workspace profile.

    The profile is imported from the niche YAML so tests exercise the same
    config the pipeline runs on. `vid` is now an effective_configs id, not a
    niche_config_versions id.
    """
    from engine import profiles, schema
    from engine.profiles.importer import import_yaml_as_workspace
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test", niche_key="history-animation",
            platform_accounts={}, status="ready",
        ))
        own_channel(conn, "ch1")
        import_yaml_as_workspace(conn, "history-animation")
        vid = profiles.pin(conn, "ch1")
    cfg = profiles.resolve_for_channel("ch1")
    return "ch1", cfg, vid


@pytest.fixture()
def connected_instagram(tmp_db, channel, monkeypatch):
    """A channel with a stored Instagram credential."""
    import base64

    from engine.credential_crypto import CredentialCipher
    from engine.credentials import CredentialService

    key = base64.urlsafe_b64encode(b"i" * 32).decode()
    monkeypatch.setenv("CREDENTIAL_KEYS_JSON", json.dumps({"v1": key}))
    monkeypatch.setenv("CREDENTIAL_ACTIVE_KEY_VERSION", "v1")
    channel_id, _, _ = channel
    service = CredentialService(CredentialCipher.from_strings({"v1": key}, "v1"))
    service.put_instagram(
        channel_id=channel_id,
        access_token="long-lived-token",
        account_id="17841400000000000",
        account_handle="testaccount",
        page_id="page-1",
    )
    return channel_id, service


@pytest.fixture()
def fake_llm(monkeypatch):
    from engine import llm as llm_mod

    # Distinct vocabulary per title so the dedupe test exercises real behaviour.
    subjects = [
        "antikythera gears", "bengal famine ledger", "norse sunstone navigation",
        "tulip futures collapse", "roman silver debasement", "baghdad paper mills",
        "polynesian wayfinding stars", "venetian glass secrecy", "inca quipu knots",
        "ottoman coffee prohibition", "dutch herring barrel", "mongol postal relay",
        "carthaginian purple dye", "swahili coast monsoon", "tibetan salt caravan",
        "genoese bill exchange", "korean movable type", "sahelian gold pilgrimage",
        "aztec chinampa yields", "hanseatic cog hulls",
    ]
    forms_cycle = ["object_as_lens", "counterfactual", "mystery_reveal",
                   "ledger", "person_pov", "two_things"]
    topics_json = json.dumps({"topics": [
        {"title": s, "angle": f"angle about {s}", "why_now": None,
         "form_key": forms_cycle[i % 6], "score": 0.5}
        for i, s in enumerate(subjects * 2)
    ]})
    script_json = json.dumps({
        "hook": "A hook.", "beats": ["b1", "b2", "b3"],
        "script": "A hook. " + " ".join(["word"] * 120),
    })
    factcheck_json = json.dumps({"claims": [
        {"claim": "Rome fell in 476.", "verdict": "supported",
         "confidence": 0.9, "evidence": "e", "sources": ["s"]},
        {"claim": "It was the largest ever.", "verdict": "unsupported",
         "confidence": 0.4, "evidence": "no source", "sources": []},
    ]})

    llm = llm_mod.FakeLLM(responses={
        "Propose": topics_json,
        "Write a narration script": script_json,
        "Revise this narration": script_json,
        "fact-checking": factcheck_json,
    })
    llm_mod.set_default(llm)
    yield llm
    llm_mod.set_default(None)  # type: ignore[arg-type]


@pytest.fixture()
def embed():
    """Deterministic hashed bag-of-words. Stands in for a real embedder well
    enough to exercise the dedupe path without a network call."""
    import zlib

    def _embed(text: str) -> list[float]:
        v = [0.0] * 128
        for tok in text.lower().split():
            v[zlib.crc32(tok.encode()) % 128] += 1.0
        return v
    return _embed


@pytest.fixture()
def fake_storage(monkeypatch):
    """Patch engine.storage with an in-memory FakeStorage instance."""
    from engine.storage import FakeStorage
    fs = FakeStorage()

    monkeypatch.setattr("engine.storage.upload", fs.upload)
    monkeypatch.setattr("engine.storage.delete", fs.delete)
    monkeypatch.setattr("engine.storage.delete_key", fs.delete_key)
    monkeypatch.setattr("engine.storage.download", fs.download)
    monkeypatch.setattr("engine.storage.presigned_url", fs.presigned_url)

    # Also patch it in each worker module that imported storage directly
    for mod in (
        "engine.workers.voicing",
        "engine.workers.visualizing",
        "engine.workers.rendering",
        "engine.workers.publishing",
    ):
        try:
            monkeypatch.setattr(f"{mod}.storage.upload", fs.upload)
            monkeypatch.setattr(f"{mod}.storage.download", fs.download)
            monkeypatch.setattr(f"{mod}.storage.presigned_url", fs.presigned_url)
        except AttributeError:
            pass

    yield fs


@pytest.fixture()
def client_and_draft(tmp_path, monkeypatch, fake_storage):
    """An authenticated project member with one editable production draft."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'references.db'}")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("ENVIRONMENT", "local")

    from fastapi.testclient import TestClient

    from engine import db, schema
    from engine.briefs.service import create_draft

    db.reset_engine()
    db.create_all()
    with db.tx() as conn:
        conn.execute(
            schema.projects.insert().values(
                id="project-1",
                display_name="Reference project",
                platform="youtube",
                timezone="UTC",
                status="active",
            )
        )
        conn.execute(
            schema.project_members.insert().values(
                id="member-1", project_id="project-1", user_id="dev-user"
            )
        )
        draft = create_draft(
            conn,
            actor_id="dev-user",
            project_id="project-1",
            operation_key="create-reference-draft",
            request={"brief": {"core_idea": "भारत की पहली रेल"}},
        )

    from api.app import app

    with TestClient(app, raise_server_exceptions=True) as client:
        yield client, draft["id"], fake_storage
    db.reset_engine()


@pytest.fixture()
def video_at_voicing(tmp_db, channel, fake_llm):
    """Insert a video that has completed Gate 2 and is ready to voice."""
    from engine import pipeline, schema
    from engine.workers import topics as topics_worker

    ch_id, cfg, _ = channel
    topics_worker.propose_batch(ch_id, n=1)

    v = schema.videos
    with tmp_db.tx() as conn:
        vid_id = conn.execute(
            __import__("sqlalchemy").select(v.c.id).order_by(v.c.created_at).limit(1)
        ).scalar_one()

    pipeline.gate_action(vid_id, "approve")   # gate 1
    pipeline.tick(limit=10)                    # scripting + fact_checking
    pipeline.gate_action(vid_id, "approve")   # gate 2
    pipeline.tick(limit=1)                     # start_production -> voicing

    return vid_id, ch_id
