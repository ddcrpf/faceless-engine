from __future__ import annotations

import json

import pytest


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
    from engine import niche as niche_mod
    from engine import schema
    cfg = niche_mod.load("history-animation")
    vid = niche_mod.snapshot(cfg)
    with tmp_db.tx() as conn:
        conn.execute(schema.channels.insert().values(
            id="ch1", display_name="Test", niche_key=cfg.key, platform_accounts={},
            status="ready",
        ))
    return "ch1", cfg, vid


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
