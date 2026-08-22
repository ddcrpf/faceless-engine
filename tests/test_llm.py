"""The Anthropic shim must survive the SDK's sampling-parameter removal.

`anthropic` 1.0.0 deleted `temperature`, `top_p` and `top_k` from
`Messages.create()`. The shim passed `temperature=` as a keyword, so every
live call raised `TypeError` in production while the test suite stayed green
against the older SDK pinned in the local venv.

The fakes here mirror the 1.0.0 keyword set exactly -- no `**kwargs` catch-all --
because a permissive fake is what let the breakage through in the first place.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from engine import llm as llm_mod
from engine import spend


@pytest.fixture()
def live(monkeypatch):
    monkeypatch.setenv(spend.ENV_VAR, "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")


def _msg(text: str = "{}"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def _client(calls: list):
    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(
                *,
                model,
                max_tokens,
                messages,
                system=None,
                tools=None,
                thinking=None,
                output_config=None,
                cache_control=None,
                extra_body=None,
            ):
                """The anthropic 1.0.0 signature. Deliberately no **kwargs."""
                calls.append(
                    {
                        "model": model,
                        "messages": messages,
                        "extra_body": extra_body,
                        "cache_control": cache_control,
                    }
                )
                return _msg()

    return FakeClient()


def test_temperature_is_not_an_sdk_keyword(live):
    """The exact production failure: TypeError before a single token is spent."""
    calls: list = []
    with patch("anthropic.Anthropic", return_value=_client(calls)):
        llm_mod.AnthropicLLM().complete("hello", temperature=0.9)

    assert len(calls) == 1


def test_temperature_still_reaches_the_request_body(live):
    """Dropping the parameter would be a silent behaviour change, not a fix.

    Fact-checking calls at 0.0 deliberately -- a grader that varies run to run
    is not a grader. The API default is 1.0, so a dropped `temperature` turns
    the most deterministic call in the pipeline into the least.
    """
    calls: list = []
    with patch("anthropic.Anthropic", return_value=_client(calls)):
        llm_mod.AnthropicLLM().complete("check this", temperature=0.0)

    assert calls[0]["extra_body"] == {"temperature": 0.0}


def test_truncated_output_raises_instead_of_returning_partial_text(live):
    """A response cut off at max_tokens is not a result, it is a failure.

    Returning the partial text hands the caller a truncated JSON document,
    which surfaces three layers away as `JSONDecodeError: Unterminated
    string` -- a message that points at the parser rather than the token
    budget. Worse for fact-checking: a half-read claims list would look like
    a complete one, and a claim that was never checked would be recorded as
    though it had been.
    """
    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(*, model, max_tokens, messages, system=None, tools=None,
                       thinking=None, output_config=None, cache_control=None,
                       extra_body=None):
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text='{"claims": [{"clai')],
                    stop_reason="max_tokens",
                    usage=SimpleNamespace(input_tokens=10, output_tokens=4000),
                )

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        with pytest.raises(llm_mod.Truncated, match="max_tokens"):
            llm_mod.AnthropicLLM().complete("check this", max_tokens=4000)


def test_exhausted_continuations_raise_instead_of_returning_partial_text(live):
    """A server-tool loop that never finishes is a failure, not a short answer.

    The loop breaks after MAX_CONTINUATIONS and returns whatever text it has
    joined so far. On the first live fact-check that was a bare `[`, which
    surfaced as `JSONDecodeError: Expecting value: line 1 column 2` -- and,
    because the worker records cost only after parsing, the searches and
    tokens it had already burned were never written to the ledger.
    """
    class FakeClient:
        class messages:  # noqa: N801
            @staticmethod
            def create(*, model, max_tokens, messages, system=None, tools=None,
                       thinking=None, output_config=None, cache_control=None,
                       extra_body=None):
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text="[")],
                    stop_reason="pause_turn",
                    usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                )

    with patch("anthropic.Anthropic", return_value=FakeClient()):
        with pytest.raises(llm_mod.Truncated, match="pause"):
            llm_mod.AnthropicLLM().complete("check this", tools=[{"name": "web_search"}])


def test_continuations_read_a_cached_prefix_instead_of_re_paying_for_it(live):
    """Every pause_turn resend carries the whole assistant turn back as input,
    web-search result blocks included.

    The first live fact-check paid 247,134 input tokens to check a 139-word
    script -- 84% of its 88.49c -- because that repeated prefix was billed at
    full price on every leg. Cache reads are a tenth of input price, and
    `_price` already accounts for both cache tiers, so the only thing missing
    was asking for the cache.
    """
    calls: list = []
    with patch("anthropic.Anthropic", return_value=_client(calls)):
        llm_mod.AnthropicLLM().complete("check this", tools=[{"name": "web_search"}])

    assert calls[0]["cache_control"] == {"type": "ephemeral"}
