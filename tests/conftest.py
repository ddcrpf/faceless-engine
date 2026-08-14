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
