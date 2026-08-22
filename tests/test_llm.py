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
                extra_body=None,
            ):
                """The anthropic 1.0.0 signature. Deliberately no **kwargs."""
                calls.append(
                    {"model": model, "messages": messages, "extra_body": extra_body}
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
