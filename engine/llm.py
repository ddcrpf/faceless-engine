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
    # Summed across every continuation of a multi-turn call (see
    # AnthropicLLM.MAX_CONTINUATIONS) -- `raw` only ever holds the final
    # message, so reading tokens from raw.usage would undercount.
    input_tokens: int = 0
    output_tokens: int = 0
    # Same accumulation concern as the token counts above: web search is
    # billed separately from tokens (see WEB_SEARCH_CENTS) and only ever
    # shows up per-call, so it must be summed across continuations too.
    web_searches: int = 0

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
                 max_tokens: int = 4000, tools: list | None = None,
                 max_input_bytes: int | None = None,
                 max_spend_cents: float | None = None) -> Completion:
        raise NotImplementedError


@dataclass
class FakeLLM(LLM):
    """Deterministic canned responses keyed by substring. For tests."""

    responses: dict[str, str] = field(default_factory=dict)
    calls: list[dict] = field(default_factory=list)
    default: str = "{}"
    # Real calls cost money, so tests that care about the cost ledger can make
    # the fake cost money too. Defaults to free so existing tests are unchanged.
    cost_cents: float = 0.0
    # Same idea, for tests that assert on the token counts threaded into the
    # cost ledger. Defaults to 0 so existing tests are unchanged.
    input_tokens: int = 0
    output_tokens: int = 0
    # Same idea, for tests that assert on web search spend. Defaults to 0 so
    # existing tests are unchanged.
    web_searches: int = 0

    def complete(self, prompt: str, **kw) -> Completion:
        self.calls.append({"prompt": prompt, **kw})
        for needle, out in self.responses.items():
            if needle in prompt:
                return Completion(text=out, cost_cents=self.cost_cents, model="fake",
                                   input_tokens=self.input_tokens, output_tokens=self.output_tokens,
                                   web_searches=self.web_searches)
        return Completion(text=self.default, cost_cents=self.cost_cents, model="fake",
                           input_tokens=self.input_tokens, output_tokens=self.output_tokens,
                           web_searches=self.web_searches)


class IncompleteResponse(RuntimeError):
    """A call that billed but produced no usable answer.

    Carries the spend accumulated before it gave up, because the provider
    charges the moment it answers. Without this the caller has an exception
    and no way to say what it cost, so the money leaves the account and never
    reaches the ledger.
    """

    def __init__(self, message: str, completion: Completion):
        super().__init__(message)
        self.completion = completion


class Refusal(IncompleteResponse):
    """The model declined the request. Not retryable with the same prompt."""


class Truncated(IncompleteResponse):
    """The response hit max_tokens. The text is partial, so it is not a result.

    Raised rather than returned because every caller here parses the text as
    a whole document. A partial fact-check list is the dangerous case: it
    reads as a complete one, so claims that were never checked would be
    recorded as though they had been.
    """


class SpendCeilingReached(IncompleteResponse):
    """The next request would cross the ceiling this call was given.

    Raised *before* that request is sent, so the ceiling bounds what leaves the
    account rather than describing what already left it. Carries the spend
    accumulated so far, like every other incomplete result.
    """


class InputCeilingExceeded(IncompleteResponse):
    """A request larger than the caller's input-byte ceiling. Never sent."""


class UnknownModelPrice(RuntimeError):
    """No price entry for this model. Better than silently billing it wrong."""


# Anthropic bills server-side web search separately from tokens -- a fixed
# rate per search, on top of whatever the surrounding call costs. Named and
# kept beside PRICES so a repricing updates one place, not a formula.
WEB_SEARCH_CENTS = 1.0   # $10 per 1,000 searches

# Cents per 1M tokens, per model. A missing entry raises rather than falling
# back: a wrong cost is worse than a loud failure, because budget caps get
# built on these numbers.
#
# Module level so cost estimation can read the same table the ledger bills
# from. A second copy would let an estimate and a charge disagree, which is
# exactly what a creator authorizing a maximum cost is trusting not to happen.
MODEL_PRICES: dict[str, dict[str, float]] = {
    "claude-sonnet-4-6": {"in": 300.0, "out": 1500.0},
}

#: Characters per token for Latin text, when sizing a prompt nobody has sent
#: yet. Anthropic does not publish a tokenizer, and calling `count_tokens`
#: would be a network request -- which a cost preview must never make.
#:
#: An approximation like this can describe a likely size. It cannot bound a
#: bill, so nothing that authorizes spend may be derived from it.
CHARS_PER_TOKEN = 4


def estimate_tokens(text: str, *, chars_per_token: float = CHARS_PER_TOKEN) -> int:
    """Approximate token count for text that has not been sent anywhere.

    Pure and offline by design. This is an estimator for previews, never a
    substitute for the usage numbers a real response reports -- the ledger
    always bills from `Completion.input_tokens` and `output_tokens`.

    `chars_per_token` is a parameter because the ratio is script-dependent:
    Devanagari tokenizes far denser than Latin, so a caller estimating Hindi
    narration must pass its own ratio rather than inherit an English default
    that would understate the count several times over.
    """
    if not text or chars_per_token <= 0:
        return 0
    return max(1, int(len(text) // chars_per_token))


#: Cache creation bills at 1.25x the input rate (the 5-minute-TTL write rate),
#: which is the most expensive way an input token can be counted. A ceiling
#: prices every input token at that rate, because it must be an upper bound.
CACHE_WRITE_MULTIPLIER = 1.25


def _payload_bytes(value: Any) -> int:
    """Size of anything that may end up in a request body.

    Continuations carry provider-built content blocks, not plain strings, so
    this walks whatever shape it is given and falls back to the object's own
    text. It over-counts rather than under-counts: a ceiling that under-counts
    is not a ceiling.
    """
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, bytes | bytearray):
        return len(value)
    if isinstance(value, dict):
        return sum(_payload_bytes(k) + _payload_bytes(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return sum(_payload_bytes(item) for item in value)
    if value is None or isinstance(value, bool | int | float):
        return len(str(value).encode("utf-8"))
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return _payload_bytes(dump())
        except Exception:  # noqa: BLE001 - fall back to the object's own text
            pass
    return len(str(value).encode("utf-8"))


def search_allowance(tools: list | None) -> int:
    """The documented search budget of one request, from the tool definitions."""
    total = 0
    for tool in tools or []:
        if isinstance(tool, dict):
            uses = tool.get("max_uses")
            if isinstance(uses, int) and not isinstance(uses, bool) and uses > 0:
                total += uses
    return total


def call_ceiling_cents(
    model: str, *, input_bytes: int, max_tokens: int, searches: int = 0
) -> float:
    """The most one request to `model` can bill.

    Input is priced by bytes, not by an estimated token count: a byte-level
    tokenizer never emits more tokens than the request has bytes, so bytes are
    an upper bound where an estimate is only a guess. Output is priced at
    `max_tokens`, which the provider enforces. Server-side searches are priced
    at the documented allowance of the request.
    """
    try:
        price = MODEL_PRICES[model]
    except KeyError as exc:
        raise UnknownModelPrice(model) from exc
    tokens = (
        input_bytes * price["in"] * CACHE_WRITE_MULTIPLIER + max_tokens * price["out"]
    ) / 1_000_000
    return tokens + searches * WEB_SEARCH_CENTS


def token_cents(model: str, input_tokens: int, output_tokens: int) -> float:
    """Token cost in cents, using the same table `AnthropicLLM._price` bills from.

    Cache tiers are not modelled here: an estimate cannot know what will still
    be cached, and assuming a discount would understate the high bound.
    """
    try:
        price = MODEL_PRICES[model]
    except KeyError as exc:
        raise UnknownModelPrice(model) from exc
    return (input_tokens * price["in"] + output_tokens * price["out"]) / 1_000_000


class AnthropicLLM(LLM):
    #: The shared table above, not a copy: repricing must move both.
    PRICES = MODEL_PRICES

    #: A server-side tool (web search) runs its own loop and may stop with
    #: `pause_turn` when it hits the iteration limit. Resending continues it.
    #: Bounded so a pathological search cannot loop forever. A retrieval-heavy
    #: fact-check was observed exhausting 5 while still paused, so the bound is
    #: set above what real work needs -- exhausting it now means something is
    #: wrong, not that the budget was merely tight.
    MAX_CONTINUATIONS = 12

    def __init__(self, model: str = "claude-sonnet-4-6") -> None:
        self.model = model

    def _price(self, usage, model_id: str) -> float:
        try:
            p = self.PRICES[model_id]
        except KeyError as exc:
            raise UnknownModelPrice(model_id) from exc
        cost = (
            usage.input_tokens * p["in"] + usage.output_tokens * p["out"]
        ) / 1_000_000
        # Cache tiers when the response reports them: writes 1.25x input,
        # reads 0.1x input. The 1.25x is the 5-minute-TTL write rate; the
        # 1-hour TTL write rate is 2x. If 1h caching is ever adopted here,
        # this rate must change too or cost is undercounted by ~37%. Not
        # every response carries these attributes.
        cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cr = getattr(usage, "cache_read_input_tokens", 0) or 0
        cost += (cw * p["in"] * 1.25 + cr * p["in"] * 0.1) / 1_000_000
        return cost

    def complete(self, prompt: str, *, system=None, model=None, temperature=0.8,
                 max_tokens=4000, tools=None, max_input_bytes=None,
                 max_spend_cents=None) -> Completion:
        import anthropic  # imported lazily so tests don't need the SDK

        from engine import spend

        spend.assert_live("anthropic")
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        model_id = model or self.model

        messages: list[dict] = [{"role": "user", "content": prompt}]
        chunks: list[str] = []
        cost = 0.0
        # Accumulated the same way `cost` is: `raw` below only ever holds the
        # final message, but every continuation is a separately billed call,
        # so tokens must be summed across the loop, not read off the last one.
        input_tokens = 0
        output_tokens = 0
        web_searches = 0
        msg = None

        for _ in range(self.MAX_CONTINUATIONS):
            kw: dict = {
                "model": model_id,
                "max_tokens": max_tokens,
                "messages": messages,
                # anthropic 1.0.0 removed temperature/top_p/top_k from
                # Messages.create() -- the current models reject them, but
                # claude-sonnet-4-6 still honours temperature on the wire.
                # extra_body puts it in the request body without going through
                # the removed keyword, so this works on either SDK generation.
                # Drop this the day the model moves to one that 400s on it,
                # and re-tune factcheck determinism deliberately rather than
                # inheriting the API default of 1.0 by accident.
                "extra_body": {"temperature": temperature},
                # Every pause_turn resend carries the previous assistant turn
                # -- including its web-search result blocks -- back as input.
                # Uncached, a retrieval-heavy fact-check billed 247k input
                # tokens for a 139-word script. Auto-caching marks the last
                # cacheable block, so the next leg reads that prefix at a
                # tenth of input price instead of re-paying for it.
                "cache_control": {"type": "ephemeral"},
            }
            if system:
                kw["system"] = system
            if tools:
                kw["tools"] = tools

            # Both checks run before the request leaves this process, which is
            # what makes them ceilings on spend rather than reports of it. A
            # continuation carries the previous assistant turn -- including
            # every server-side search result -- back as input, so this is the
            # only place the growth of a retrieval loop can be refused.
            request_bytes = _payload_bytes(kw)
            billed = cost + web_searches * WEB_SEARCH_CENTS
            if max_input_bytes is not None and request_bytes > max_input_bytes:
                raise InputCeilingExceeded(
                    f"{model_id} request is {request_bytes} bytes against a "
                    f"{max_input_bytes} byte ceiling",
                    Completion(
                        text="".join(chunks), cost_cents=cost, model=model_id, raw=msg,
                        input_tokens=input_tokens, output_tokens=output_tokens,
                        web_searches=web_searches,
                    ),
                )
            if max_spend_cents is not None:
                projected = billed + call_ceiling_cents(
                    model_id,
                    input_bytes=request_bytes,
                    max_tokens=max_tokens,
                    searches=search_allowance(tools),
                )
                if projected > max_spend_cents:
                    raise SpendCeilingReached(
                        f"{model_id} would bill up to {projected:.2f}c against a "
                        f"{max_spend_cents:.2f}c ceiling",
                        Completion(
                            text="".join(chunks), cost_cents=cost, model=model_id,
                            raw=msg, input_tokens=input_tokens,
                            output_tokens=output_tokens, web_searches=web_searches,
                        ),
                    )

            msg = client.messages.create(**kw)
            cost += self._price(msg.usage, model_id)
            input_tokens += msg.usage.input_tokens
            output_tokens += msg.usage.output_tokens
            # `server_tool_use` is absent on responses that used no server
            # tool at all, not present-and-zero -- default at both levels.
            stu = getattr(msg.usage, "server_tool_use", None)
            web_searches += getattr(stu, "web_search_requests", 0) or 0

            # Check before reading content: a refusal can carry no text at all.
            stop_reason = getattr(msg, "stop_reason", None)

            if stop_reason in ("refusal", "max_tokens"):
                # What was billed before giving up. Built here rather than in a
                # closure so it captures this iteration's totals, not the last.
                spent = Completion(
                    text="".join(chunks), cost_cents=cost, model=model_id, raw=msg,
                    input_tokens=input_tokens, output_tokens=output_tokens,
                    web_searches=web_searches,
                )
                if stop_reason == "refusal":
                    raise Refusal(f"{model_id} declined the request", spent)
                raise Truncated(
                    f"{model_id} hit max_tokens={max_tokens}; response is partial",
                    spent,
                )

            chunks.append(
                "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
            )

            if stop_reason != "pause_turn":
                break

            # Server-side tool loop paused. Resend with the partial assistant
            # turn appended -- no extra user message, the API resumes on its own.
            messages = [
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": msg.content},
            ]
        else:
            # Fell out of the loop still paused: the server-tool loop never
            # reached an answer. The joined text is a fragment, and returning
            # it is the same silent-partial trap as max_tokens.
            raise Truncated(
                f"{model_id} was still paused after "
                f"{self.MAX_CONTINUATIONS} continuations; response is partial",
                Completion(
                    text="".join(chunks), cost_cents=cost, model=model_id, raw=msg,
                    input_tokens=input_tokens, output_tokens=output_tokens,
                    web_searches=web_searches,
                ),
            )

        return Completion(
            text="".join(chunks), cost_cents=cost, model=model_id, raw=msg,
            input_tokens=input_tokens, output_tokens=output_tokens,
            web_searches=web_searches,
        )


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
