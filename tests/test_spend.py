"""The spend guard: no paid provider is reachable without ENGINE_LIVE.

This is the test that has to hold for `--dry-run` to mean what it says. The old
flag only swapped the LLM while claiming "no spend", so a video sitting in
voicing/visualizing/publishing still made real, billable calls.
"""

from __future__ import annotations

import pytest

from engine import spend

# Every paid accessor, and the provider name it should report.
PAID_ACCESSORS = [
    ("elevenlabs", "engine.workers.voicing", "_api_key"),
    ("replicate", "engine.workers.visualizing", "_replicate_key"),
    ("youtube", "engine.workers.publishing", "_yt_credentials"),
    ("instagram", "engine.workers.publishing", "_ig_token"),
]


@pytest.fixture(autouse=True)
def _no_live(monkeypatch):
    monkeypatch.delenv(spend.ENV_VAR, raising=False)


@pytest.mark.parametrize("provider,module,attr", PAID_ACCESSORS)
def test_accessor_refuses_without_engine_live(provider, module, attr, monkeypatch):
    import importlib

    mod = importlib.import_module(module)
    # Set the credential so we prove the *guard* blocks it, not a missing key.
    for var in ("ELEVENLABS_API_KEY", "REPLICATE_API_KEY", "IG_ACCESS_TOKEN",
                "YT_REFRESH_TOKEN", "YT_CLIENT_ID", "YT_CLIENT_SECRET"):
        monkeypatch.setenv(var, "set-but-must-not-be-used")

    with pytest.raises(spend.DryRunViolation) as exc:
        getattr(mod, attr)()
    assert provider in str(exc.value)


def test_llm_refuses_without_engine_live(monkeypatch):
    from engine import llm as llm_mod

    monkeypatch.setenv("ANTHROPIC_API_KEY", "set-but-must-not-be-used")
    with pytest.raises(spend.DryRunViolation) as exc:
        llm_mod.AnthropicLLM().complete("hello")
    assert "anthropic" in str(exc.value)


def test_is_live_accepts_common_truthy_spellings(monkeypatch):
    for value in ("1", "true", "TRUE", "yes", "on"):
        monkeypatch.setenv(spend.ENV_VAR, value)
        assert spend.is_live(), value
    for value in ("0", "false", "no", "", "  "):
        monkeypatch.setenv(spend.ENV_VAR, value)
        assert not spend.is_live(), value


def test_dry_run_flag_clears_the_switch(monkeypatch):
    """`--dry-run` must actually revoke authorisation, not just swap the LLM."""
    from engine.cli import _maybe_dry_run

    monkeypatch.setenv(spend.ENV_VAR, "1")
    assert spend.is_live()

    class Args:
        dry_run = True

    assert _maybe_dry_run(Args()) is True
    assert not spend.is_live()
