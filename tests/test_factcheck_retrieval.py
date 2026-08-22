"""The fact-checker needs retrieval, and the config must enforce it.

`cfg.get("factcheck_tools")` was undefined in every niche, so every call passed
`tools=None`. The checker graded claims from memory and returned `sources` URLs
it had invented -- authoritative-looking output that made Gate 2 slower, not
faster, because you had to verify everything yourself anyway.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from engine import llm as llm_mod
from engine import niche as niche_mod
from engine import spend

# --------------------------------------------------------------------------
# Config enforcement
# --------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["history-animation", "science-discovery"])
def test_shipped_niches_give_the_factchecker_tools(key):
    cfg = niche_mod.load(key)
    tools = cfg.get("factcheck_tools")
    assert tools, f"{key} has no factcheck_tools"
    assert any(t["name"] == "web_search" for t in tools), "no web search tool"


def test_validate_rejects_a_niche_with_no_factcheck_tools():
    cfg = copy.deepcopy(niche_mod.load("history-animation").raw)
    cfg.pop("factcheck_tools")
    with pytest.raises(niche_mod.ConfigError, match="factcheck_tools"):
        niche_mod.validate(cfg)


def test_validate_rejects_placeholder_voice_id():
    """`REPLACE_ME` passed validation and 404'd on every voicing call."""
    cfg = copy.deepcopy(niche_mod.load("history-animation").raw)
    cfg["voice"]["voice_id"] = "REPLACE_ME"
    with pytest.raises(niche_mod.ConfigError, match="placeholder"):
        niche_mod.validate(cfg)


def test_factcheck_worker_passes_the_tools_through(tmp_db, channel, fake_llm):
    """The worker must actually hand the tools to the model."""
    from sqlalchemy import select

    from engine import pipeline, schema
    from engine.states import State
    from engine.workers import factcheck  # noqa: F401
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid = conn.execute(select(v.c.id).limit(1)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="Rome fell in 476.",
            word_count=4, est_duration_s=2.0,
        ))
        conn.execute(v.update().where(v.c.id == vid).values(
            state=State.FACT_CHECKING.value
        ))

    fake_llm.responses["fact-checking"] = '{"claims": []}'
    pipeline.tick(limit=1)

    fc_calls = [c for c in fake_llm.calls if "fact-checking" in c["prompt"]]
    assert fc_calls, "fact-check worker never ran"
    tools = fc_calls[0].get("tools")
    assert tools, "fact-checker was called with no tools -- it has no retrieval"
    assert tools[0]["name"] == "web_search"


def _factcheck_video(tmp_db, channel):
    """A video sitting in FACT_CHECKING with a script version, ready to tick."""
    from sqlalchemy import select

    from engine import schema
    from engine.states import State
    from engine.workers import topics as topics_worker

    ch_id, _, _ = channel
    topics_worker.propose_batch(ch_id, n=1)
    v = schema.videos
    with tmp_db.tx() as conn:
        vid = conn.execute(select(v.c.id).limit(1)).scalar_one()
        conn.execute(schema.script_versions.insert().values(
            video_id=vid, n=1, source="ai_draft", body="Rome fell in 476.",
            word_count=4, est_duration_s=2.0,
        ))
        conn.execute(v.update().where(v.c.id == vid).values(
            state=State.FACT_CHECKING.value
        ))
    return vid


def test_web_search_invocations_are_recorded(tmp_db, channel, fake_llm):
    """Web searches performed during fact-checking must land in the ledger,
    as their own attributable cost event -- not buried in the token cost."""
    from engine import pipeline, schema
    from engine.llm import WEB_SEARCH_CENTS
    from engine.workers import factcheck  # noqa: F401

    _factcheck_video(tmp_db, channel)
    fake_llm.responses["fact-checking"] = '{"claims": []}'
    fake_llm.web_searches = 2
    pipeline.tick(limit=1)

    with tmp_db.tx() as conn:
        rows = conn.execute(schema.cost_events.select().where(
            schema.cost_events.c.detail.like("web_search%")
        )).all()

    assert len(rows) == 1, "web search invocations must reach the cost ledger"
    assert rows[0].detail == "web_search:2"
    assert rows[0].cents == pytest.approx(2 * WEB_SEARCH_CENTS)


def test_zero_web_searches_writes_no_cost_row(tmp_db, channel, fake_llm):
    """A fact-check that performed no searches must not litter the ledger
    with a spurious zero row -- relies on cost.record()'s early return."""
    from engine import pipeline, schema
    from engine.workers import factcheck  # noqa: F401

    _factcheck_video(tmp_db, channel)
    fake_llm.responses["fact-checking"] = '{"claims": []}'
    pipeline.tick(limit=1)  # fake_llm.web_searches defaults to 0

    with tmp_db.tx() as conn:
        rows = conn.execute(schema.cost_events.select().where(
            schema.cost_events.c.detail.like("web_search%")
        )).all()

    assert rows == []


# --------------------------------------------------------------------------
# pause_turn: the server-side search loop can stop mid-work
# --------------------------------------------------------------------------


def _msg(text: str, stop_reason: str, in_tok: int = 100, out_tok: int = 50,
         web_searches: int | None = None):
    usage_kw = {"input_tokens": in_tok, "output_tokens": out_tok}
    if web_searches is not None:
        # Mirrors the real SDK shape: usage.server_tool_use.web_search_requests.
        usage_kw["server_tool_use"] = SimpleNamespace(web_search_requests=web_searches)
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(**usage_kw),
    )


@pytest.fixture()
def live(monkeypatch):
    monkeypatch.setenv(spend.ENV_VAR, "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")


def test_pause_turn_is_resumed_and_text_is_joined(live):
    """A paused search must continue, not silently return a half answer.

    Without this the SDK hands back a truncated response with no error, and the
    fact-check JSON simply fails to parse -- burning a retry at full price.
    """
    responses = [
        _msg('{"claims": [', "pause_turn"),
        _msg('{"claim": "x", "verdict": "supported"}]}', "end_turn"),
    ]
    calls = []

    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                calls.append(kw)
                return responses[len(calls) - 1]

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        out = llm_mod.AnthropicLLM().complete("check this", tools=[{"name": "web_search"}])

    assert len(calls) == 2, "paused turn was not resumed"
    assert out.json() == {"claims": [{"claim": "x", "verdict": "supported"}]}
    # Both turns are billed.
    assert out.cost_cents == pytest.approx(2 * (100 * 300 + 50 * 1500) / 1_000_000)

    # The continuation carries the assistant turn back, and adds no user text.
    assert calls[1]["messages"][-1]["role"] == "assistant"
    assert len(calls[1]["messages"]) == 2


def test_pause_turn_accumulates_token_counts(live):
    """Completion.raw is only the final message, but every continuation is a
    billed call. Token counts must accumulate the same way cost_cents does --
    reading raw.usage after the loop would silently keep only the last leg.
    """
    responses = [
        _msg('{"claims": [', "pause_turn", in_tok=1000, out_tok=200),
        _msg('{"claim": "x", "verdict": "supported"}]}', "end_turn", in_tok=50, out_tok=30),
    ]
    calls = []

    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                calls.append(kw)
                return responses[len(calls) - 1]

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        out = llm_mod.AnthropicLLM().complete("check this", tools=[{"name": "web_search"}])

    assert len(calls) == 2, "paused turn was not resumed"
    assert out.input_tokens == 1050, "must be the sum across continuations, not the last leg"
    assert out.output_tokens == 230, "must be the sum across continuations, not the last leg"


def test_pause_turn_accumulates_web_search_counts(live):
    """Web search counts must accumulate across continuations, like tokens.

    `Completion.raw` only ever holds the final message. Multi-continuation
    calls are precisely the search-heavy ones, so reading the count off
    `raw` after the loop would undercount worst exactly where it matters most.
    """
    responses = [
        _msg('{"claims": [', "pause_turn", web_searches=2),
        _msg('{"claim": "x", "verdict": "supported"}]}', "end_turn", web_searches=3),
    ]
    calls = []

    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                calls.append(kw)
                return responses[len(calls) - 1]

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        out = llm_mod.AnthropicLLM().complete("check this", tools=[{"name": "web_search"}])

    assert len(calls) == 2, "paused turn was not resumed"
    assert out.web_searches == 5, "must be the sum across continuations, not the last leg"


def test_web_searches_defaults_to_zero_without_server_tool_use(live):
    """Most responses used no server tool, so `server_tool_use` is absent
    entirely -- not present-and-zero. Must not raise."""
    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                return _msg("{}", "end_turn")  # no web_searches kwarg -> no server_tool_use

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        out = llm_mod.AnthropicLLM().complete("check this")

    assert out.web_searches == 0


def test_pause_turn_loop_is_bounded(live):
    """A pathological search must not spin forever, and must not pretend it
    finished either. Exhausting the bound means the server-tool loop never
    reached an answer, so the joined fragment is not a result.
    """
    calls = []

    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                calls.append(kw)
                return _msg("...", "pause_turn")

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        with pytest.raises(llm_mod.Truncated):
            llm_mod.AnthropicLLM().complete("x", tools=[{"name": "web_search"}])

    assert len(calls) == llm_mod.AnthropicLLM.MAX_CONTINUATIONS


def test_refusal_is_raised_not_silently_empty(live):
    """A refusal returns HTTP 200 with no text; reading content would give ''."""
    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                return SimpleNamespace(
                    content=[],
                    stop_reason="refusal",
                    usage=SimpleNamespace(input_tokens=10, output_tokens=0),
                )

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        with pytest.raises(llm_mod.Refusal):
            llm_mod.AnthropicLLM().complete("x")

def test_factcheck_asks_for_more_output_room_than_the_shim_default(
    tmp_db, channel, fake_llm
):
    """The default budget cannot hold a real claims list.

    Every claim carries evidence and a sources array, and the checker also
    spends output tokens on web-search tool blocks before it writes any of
    them. On the first live run the response was cut mid-string; the caller
    saw `JSONDecodeError: Unterminated string`, which names the parser rather
    than the token budget, and each retry paid full price to fail the same way.
    """
    import inspect

    from engine import pipeline
    from engine.workers import factcheck  # noqa: F401

    shim_default = inspect.signature(llm_mod.LLM.complete).parameters["max_tokens"].default

    _factcheck_video(tmp_db, channel)
    fake_llm.responses["fact-checking"] = '{"claims": []}'
    pipeline.tick(limit=1)

    fc_calls = [c for c in fake_llm.calls if "fact-checking" in c["prompt"]]
    assert fc_calls, "fact-check worker never ran"
    assert fc_calls[0]["max_tokens"] > shim_default
