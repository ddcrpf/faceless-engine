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


def test_demo_summary_is_derived_not_hardcoded(tmp_db, fake_llm, capsys, monkeypatch):
    from engine.cli import main
    from engine.states import State

    # Monkeypatch board() to return impossible numbers. If cmd_demo hardcodes
    # values, these assertions fail because no plausible hardcoded string uses
    # 7 or 3. Only derived output prints the actual board counts.
    def fake_board():
        counts = {s.value: 0 for s in State}
        counts['topic_proposed'] = 7
        counts['script_review'] = 3
        return counts

    monkeypatch.setattr('engine.pipeline.board', fake_board)

    main(["demo", "--channel", "demo-ch", "--niche", "history-animation"])
    out = capsys.readouterr().out

    # These numbers can only appear if derived from board(), not hardcoded.
    assert "Gate 1 has 7 topics waiting" in out
    assert "Gate 2 has 3 scripts with fact-checks" in out
