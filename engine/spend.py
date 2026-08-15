"""The one switch that decides whether this process may spend money.

Every paid provider is reached through a key accessor. Each of those calls
`assert_live()` first, so no worker can bill anything unless ENGINE_LIVE is
explicitly set.

Why an environment variable and not a CLI flag: the process that actually runs
the paid workers is `engine.ticker`, a container entrypoint that never parses
argv. A `--dry-run` flag on the CLI could never have protected it -- and did
not: the old flag only swapped the LLM, while its docstring claimed "no API key,
no spend". A video sitting in `voicing` would make a real, billable ElevenLabs
call under `--dry-run`.

The guard is on the *key*, not on the HTTP call, because that is the single
choke point every provider shares. You cannot call a paid API without a
credential, so guarding the credential guards the spend.
"""

from __future__ import annotations

import os

ENV_VAR = "ENGINE_LIVE"

_TRUTHY = {"1", "true", "yes", "on"}


class DryRunViolation(RuntimeError):
    """A paid provider was reached without ENGINE_LIVE set.

    Not a failure of the video -- the pipeline is simply not authorised to
    spend. Callers should surface this distinctly rather than retrying it.
    """


def is_live() -> bool:
    return os.environ.get(ENV_VAR, "").strip().lower() in _TRUTHY


def assert_live(provider: str) -> None:
    """Raise unless this process is authorised to spend money.

    `provider` names the service for the error message -- "elevenlabs",
    "replicate", "youtube", "instagram", "anthropic".
    """
    if not is_live():
        raise DryRunViolation(
            f"refusing to call {provider}: {ENV_VAR} is not set. "
            f"This process is not authorised to spend money. "
            f"Set {ENV_VAR}=1 to enable live calls."
        )


def set_live(enabled: bool) -> None:
    """Force the switch for the current process only.

    Used by `--dry-run` to clear it, and by tests to exercise the live path
    with a mocked transport.
    """
    if enabled:
        os.environ[ENV_VAR] = "1"
    else:
        os.environ.pop(ENV_VAR, None)
