"""Cost has to be right before anything can be capped on it.

`videos.cost_cents` was incremented by exactly one worker (the fact-checker),
so the figure on all four gate screens showed a few cents out of a real ~$1 --
wrong in the reassuring direction. Nothing asserted the total matched its parts,
which is why nobody noticed.
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import func, select

from engine import cost, pipeline, schema
from engine.states import State


def _video(tmp_db, channel) -> str:
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        conn.execute(schema.topics.insert().values(
            id="t1", channel_id=ch_id, batch_id="b", title="T", angle="a", form_key="f",
        ))
        conn.execute(schema.videos.insert().values(
            id="v1", channel_id=ch_id, topic_id="t1",
            state=State.SCRIPTING.value, form_key="f",
        ))
    return "v1"


def _cached(tmp_db, vid: str) -> float:
    with tmp_db.tx() as conn:
        return float(conn.execute(
            select(schema.videos.c.cost_cents).where(schema.videos.c.id == vid)
        ).scalar_one())


# --------------------------------------------------------------------------
# The constant that was wrong by 100x
# --------------------------------------------------------------------------


def test_voice_cost_is_in_cents_not_dollars():
    """`0.30 / 1000` is dollars-per-char written into a cents field.

    ElevenLabs bills ~$0.30 per 1000 chars = 30 cents per 1000 = 0.03 c/char.
    A 700-char script therefore costs ~21 cents, not 0.21.
    """
    from engine.workers.voicing import _COST_PER_CHAR

    assert _COST_PER_CHAR == pytest.approx(0.03), "must be cents per character"

    seven_hundred_chars = 700 * _COST_PER_CHAR
    assert seven_hundred_chars == pytest.approx(21.0, rel=0.01)
    assert seven_hundred_chars > 1.0, "a voiced script costs more than a cent"


# --------------------------------------------------------------------------
# The ledger is the authority; videos.cost_cents is a cache of it
# --------------------------------------------------------------------------


def test_cached_total_equals_the_ledger(tmp_db, channel):
    """The assertion whose absence let the missing rollups hide."""
    ch_id, _, _ = channel
    vid = _video(tmp_db, channel)

    with tmp_db.tx() as conn:
        cost.record(conn, channel_id=ch_id, video_id=vid,
                    kind="script", provider="anthropic", cents=4.5)
        cost.record(conn, channel_id=ch_id, video_id=vid,
                    kind="factcheck", provider="anthropic", cents=12.0)
        cost.record(conn, channel_id=ch_id, video_id=vid,
                    kind="voice", provider="elevenlabs", cents=21.0)
        for i in range(11):
            cost.record(conn, channel_id=ch_id, video_id=vid,
                        kind="image", provider="replicate", cents=5.5,
                        detail=f"shot {i}")

    expected = 4.5 + 12.0 + 21.0 + 11 * 5.5
    with tmp_db.tx() as conn:
        assert cost.video_total(conn, vid) == pytest.approx(expected)
    assert _cached(tmp_db, vid) == pytest.approx(expected)

    # And the figure is in the right ballpark for a real video (~$1).
    assert 90 < expected < 130, "a video should cost roughly a dollar"


def test_channel_total_includes_spend_with_no_video(tmp_db, channel):
    """Topic batches are billed before any video exists, and some are rejected.

    Summing artifact rows per video would miss this entirely -- which is the
    reason for a ledger rather than a rollup.
    """
    ch_id, _, _ = channel
    vid = _video(tmp_db, channel)

    with tmp_db.tx() as conn:
        cost.record(conn, channel_id=ch_id, kind="topic",
                    provider="anthropic", cents=8.0)  # no video_id
        cost.record(conn, channel_id=ch_id, video_id=vid,
                    kind="script", provider="anthropic", cents=4.0)

    with tmp_db.tx() as conn:
        assert cost.channel_total(conn, ch_id) == pytest.approx(12.0)
        assert cost.video_total(conn, vid) == pytest.approx(4.0)

    assert _cached(tmp_db, vid) == pytest.approx(4.0), "unattributed spend is not on the video"


def test_channel_total_can_be_windowed(tmp_db, channel):
    """A monthly budget cap needs to ask 'how much this month'."""
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        cost.record(conn, channel_id=ch_id, kind="topic", provider="anthropic", cents=5.0)
        conn.execute(
            schema.cost_events.update().values(
                created_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=40)
            )
        )
        cost.record(conn, channel_id=ch_id, kind="topic", provider="anthropic", cents=3.0)

    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
    with tmp_db.tx() as conn:
        assert cost.channel_total(conn, ch_id) == pytest.approx(8.0)
        assert cost.channel_total(conn, ch_id, since=cutoff) == pytest.approx(3.0)


def test_zero_cost_writes_nothing(tmp_db, channel):
    """ffmpeg renders are free today; don't litter the ledger with 0.00 rows."""
    ch_id, _, _ = channel
    vid = _video(tmp_db, channel)
    with tmp_db.tx() as conn:
        cost.record(conn, channel_id=ch_id, video_id=vid,
                    kind="render", provider="ffmpeg", cents=0.0)
        n = conn.execute(select(func.count()).select_from(schema.cost_events)).scalar_one()
    assert n == 0


def test_negative_cost_is_rejected(tmp_db, channel):
    ch_id, _, _ = channel
    with tmp_db.tx() as conn, pytest.raises(ValueError):
        cost.record(conn, channel_id=ch_id, kind="script",
                    provider="anthropic", cents=-1.0)


# --------------------------------------------------------------------------
# End to end through the real workers
# --------------------------------------------------------------------------


def test_pipeline_records_spend_for_every_llm_step(tmp_db, channel, fake_llm, embed):
    """Drive real workers and confirm each paid step lands in the ledger.

    The point is that no step is silently uninstrumented -- which is exactly
    what topic proposal, script drafting and shot planning all were.
    """
    from engine.workers import factcheck  # noqa: F401
    from engine.workers import script as script_worker  # noqa: F401
    from engine.workers import topics as topics_worker

    fake_llm.cost_cents = 2.0  # make every call cost something to record
    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=2, embed=embed)

    v = schema.videos
    with tmp_db.tx() as conn:
        vid = conn.execute(select(v.c.id).limit(1)).scalar_one()
        pipeline.transition(conn, vid, State.TOPIC_APPROVED)

    pipeline.tick(limit=1)  # -> scripting
    pipeline.tick(limit=1)  # script draft -> fact_checking
    pipeline.tick(limit=1)  # fact check -> script_review

    with tmp_db.tx() as conn:
        kinds = {
            r[0] for r in conn.execute(
                select(schema.cost_events.c.kind).where(
                    schema.cost_events.c.channel_id == ch_id
                )
            )
        }

    assert "topic" in kinds, "topic batch spend not recorded"
    assert "script" in kinds, "script draft spend not recorded"
    assert "factcheck" in kinds, "fact-check spend not recorded"


# --------------------------------------------------------------------------
# Per-model pricing: a flat rate silently mispriced every non-default model
# --------------------------------------------------------------------------


def test_unknown_model_raises_rather_than_mispricing():
    """A wrong cost is worse than a loud failure -- budget caps sit on this number."""
    from engine.llm import AnthropicLLM, UnknownModelPrice

    llm = AnthropicLLM()
    usage = type("U", (), {"input_tokens": 1000, "output_tokens": 100})()
    with pytest.raises(UnknownModelPrice):
        llm._price(usage, "some-unpriced-model")


def test_price_uses_the_model_specific_rate():
    from engine.llm import AnthropicLLM

    llm = AnthropicLLM()
    usage = type("U", (), {"input_tokens": 1_000_000, "output_tokens": 0})()
    assert llm._price(usage, "claude-sonnet-4-6") == 300.0


def test_cache_tiers_priced_at_their_own_rate():
    """Cache writes at 1.25x the input rate, cache reads at 0.1x."""
    from engine.llm import AnthropicLLM

    llm = AnthropicLLM()
    usage = type("U", (), {
        "input_tokens": 0, "output_tokens": 0,
        "cache_creation_input_tokens": 1_000_000,
        "cache_read_input_tokens": 1_000_000,
    })()
    # 1_000_000 * 300.0 * 1.25 / 1e6 + 1_000_000 * 300.0 * 0.1 / 1e6
    assert llm._price(usage, "claude-sonnet-4-6") == pytest.approx(300.0 * 1.25 + 300.0 * 0.1)


def test_web_search_rate_is_one_cent():
    """$10 per 1,000 searches, billed separately from tokens by Anthropic."""
    from engine.llm import WEB_SEARCH_CENTS

    assert WEB_SEARCH_CENTS == 1.0


def test_price_without_cache_attributes_does_not_raise():
    """Not every response carries cache token counts."""
    from engine.llm import AnthropicLLM

    llm = AnthropicLLM()
    usage = type("U", (), {"input_tokens": 1_000_000, "output_tokens": 1_000_000})()
    assert llm._price(usage, "claude-sonnet-4-6") == pytest.approx(300.0 + 1500.0)


# --------------------------------------------------------------------------
# Token counts: returned by the provider on every call, previously discarded
# --------------------------------------------------------------------------


def test_record_persists_tokens_and_model(tmp_db, channel):
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        cost.record(conn, channel_id=ch_id, kind="script", provider="anthropic",
                    cents=1.5, input_tokens=1200, output_tokens=340,
                    model="claude-sonnet-4-6")
        row = conn.execute(schema.cost_events.select()).first()
    assert (row.input_tokens, row.output_tokens, row.model) == (1200, 340, "claude-sonnet-4-6")


def test_record_tokens_and_model_default_to_null(tmp_db, channel):
    """Non-LLM spend (voice, image, render) has no tokens -- must not become 0."""
    ch_id, _, _ = channel
    with tmp_db.tx() as conn:
        cost.record(conn, channel_id=ch_id, kind="render", provider="ffmpeg", cents=1.0)
        row = conn.execute(schema.cost_events.select()).first()
    assert (row.input_tokens, row.output_tokens, row.model) == (None, None, None)


# --------------------------------------------------------------------------
# Spend that happened but produced no usable answer
# --------------------------------------------------------------------------


def test_unparseable_response_still_lands_in_the_ledger(tmp_db, channel, fake_llm):
    """The provider bills the moment it answers, not when we manage to parse it.

    Every worker recorded cost *after* `out.json()`, so a malformed or
    truncated response was billed by Anthropic and invisible here. The first
    live fact-check burned two such attempts -- real tokens, real web searches,
    zero ledger rows -- and left the video's cost reading far below the truth,
    wrong in the reassuring direction, which is the direction that matters when
    budget caps get built on it.
    """
    from engine.workers import factcheck  # noqa: F401

    ch_id, _, _ = channel
    vid = _video(tmp_db, channel)
    with tmp_db.tx() as conn:
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="Rome fell in 476.",
            word_count=4, est_duration_s=2.0,
        ))
        conn.execute(schema.videos.update().where(schema.videos.c.id == vid).values(
            state=State.FACT_CHECKING.value
        ))

    # A truncated claims list: billed in full, parses to nothing.
    fake_llm.responses["fact-checking"] = "[{"
    fake_llm.cost_cents = 88.49
    fake_llm.web_searches = 8

    pipeline.tick(limit=1)

    with tmp_db.tx() as conn:
        rows = conn.execute(
            select(schema.cost_events.c.kind, schema.cost_events.c.cents,
                   schema.cost_events.c.detail)
            .where(schema.cost_events.c.video_id == vid)
        ).all()

    assert rows, "spend happened and nothing recorded it"
    assert sum(r.cents for r in rows) == pytest.approx(88.49 + 8 * 1.0)
