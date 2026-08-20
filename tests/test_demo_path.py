from __future__ import annotations

from engine import schema


def test_cmd_init_creates_ready_channel(tmp_db):
    from engine.cli import main
    main(["init", "--channel", "demo-ch", "--niche", "history-animation"])
    with tmp_db.tx() as conn:
        status = conn.execute(
            schema.channels.select().where(schema.channels.c.id == "demo-ch")
        ).first().status
    assert status == "ready", "claim() requires status=='ready' or tick() claims nothing"


def test_demo_summary_is_derived_not_hardcoded(tmp_db, fake_llm, capsys):
    from engine.cli import main
    main(["demo", "--channel", "demo-ch", "--niche", "history-animation"])
    out = capsys.readouterr().out
    from engine import pipeline
    counts = pipeline.board()
    assert f"Gate 2 has {counts['script_review']}" in out
