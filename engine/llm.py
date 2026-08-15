"""Thin LLM shim.

Deliberately minimal: one `complete()` that returns text + cost, and a
`FakeLLM` so the pipeline is testable without network or spend. Swap the
`_anthropic` body for whatever provider you settle on -- nothing else in the
codebase knows which one it is.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Completion:
    text: str
    cost_cents: float = 0.0
    model: str = ""
    raw: Any = None

    def json(self) -> Any:
        """Parse a JSON payload out of the response, tolerating code fences."""
        t = self.text.strip()
        m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
        if m:
            t = m.group(1).strip()
        start = min((i for i in (t.find("{"), t.find("[")) if i != -1), default=-1)
        if start > 0:
            t = t[start:]
        return json.loads(t)


class LLM:
    def complete(self, prompt: str, *, system: str | None = None,
                 model: str | None = None, temperature: float = 0.8,
                 max_tokens: int = 4000, tools: list | None = None) -> Completion:
        raise NotImplementedError


@dataclass
class FakeLLM(LLM):
    """Deterministic canned responses keyed by substring. For tests."""

    responses: dict[str, str] = field(default_factory=dict)
    calls: list[dict] = field(default_factory=list)
    default: str = "{}"

    def complete(self, prompt: str, **kw) -> Completion:
        self.calls.append({"prompt": prompt, **kw})
        for needle, out in self.responses.items():
            if needle in prompt:
                return Completion(text=out, cost_cents=0.0, model="fake")
        return Completion(text=self.default, cost_cents=0.0, model="fake")


class AnthropicLLM(LLM):
    # Prices in cents per 1M tokens. Update when you pick your models.
    PRICES = {"in": 300.0, "out": 1500.0}

    def __init__(self, model: str = "claude-sonnet-4-6") -> None:
        self.model = model

    def complete(self, prompt: str, *, system=None, model=None, temperature=0.8,
                 max_tokens=4000, tools=None) -> Completion:
        import anthropic  # imported lazily so tests don't need the SDK

        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        kw: dict = {
            "model": model or self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kw["system"] = system
        if tools:
            kw["tools"] = tools
        msg = client.messages.create(**kw)
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        cost = (
            msg.usage.input_tokens * self.PRICES["in"]
            + msg.usage.output_tokens * self.PRICES["out"]
        ) / 1_000_000
        return Completion(text=text, cost_cents=cost, model=kw["model"], raw=msg)


_default: LLM | None = None


def default() -> LLM:
    global _default
    if _default is None:
        _default = AnthropicLLM()
    return _default


def set_default(llm: LLM) -> None:
    """Test/CLI hook."""
    global _default
    _default = llm
