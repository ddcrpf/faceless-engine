"""Product sentences for the internal codes the API must not forward.

Engine diagnostics name environment variables, file paths, provider errors, and
exception classes. They belong in logs and in the CLI, not in a response a
creator surface can reach -- membership here is all-or-nothing, so there is no
"operator only" endpoint to hide them behind.

Every map is closed. An unrecognised code falls back to a generic sentence
rather than leaking the text it came from, so a new engine failure mode is
silent rather than unsafe.
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# Channel readiness
# --------------------------------------------------------------------------

#: Conditions the creator can act on themselves.
_CONNECTION_PROBLEMS = {
    "youtube.not_connected": "Connect a YouTube account to publish from this channel.",
    "youtube.not_verified": (
        "Verify the connected YouTube account before publishing."
    ),
    "instagram.not_connected": (
        "Connect an Instagram account to publish from this channel."
    ),
    "instagram.not_verified": (
        "Verify the connected Instagram account before publishing."
    ),
    "instagram.expiring": (
        "The Instagram connection expires within seven days. Reconnect it to "
        "avoid an interrupted publication."
    ),
    "channel.not_ready": (
        "This channel is not active, so no new videos will be produced."
    ),
    "channel.missing": "This channel is no longer available.",
    "platforms.invalid": (
        "The selected publishing platform is not available for this channel."
    ),
    "spend.dry_run": (
        "This project is in preview mode. No paid work runs and nothing is "
        "published until it is switched to live."
    ),
}

#: One sentence for everything that is a deployment concern. These collapse
#: into a single entry: five unset provider keys are one problem to a creator,
#: and enumerating them would name the variables we are trying not to expose.
_SYSTEM_PROBLEM = (
    "This project cannot run yet because of a system configuration problem. "
    "It has been recorded for the operators; no action is needed from you."
)


def project_preflight(problems) -> list[dict]:
    """Creator-safe view of `engine.preflight` output.

    Deployment problems deduplicate by severity so the count a creator sees is
    the count of things that are actually distinct to them.
    """
    projected: list[dict] = []
    system_severities: set[str] = set()
    for problem in problems:
        sentence = _CONNECTION_PROBLEMS.get(problem.code)
        if sentence is None:
            system_severities.add(problem.severity)
            continue
        projected.append(
            {
                "severity": problem.severity,
                "area": problem.where,
                "message": sentence,
            }
        )
    for severity in sorted(system_severities):
        projected.append(
            {"severity": severity, "area": "system", "message": _SYSTEM_PROBLEM}
        )
    return projected


# --------------------------------------------------------------------------
# Stopped and held productions
# --------------------------------------------------------------------------

#: `videos.hold_reason` is a closed set of codes written by the pipeline. Unlike
#: `videos.last_error`, which is `f"{type(exc).__name__}: {exc}"` and can carry
#: a provider URL, these are safe to translate.
_HOLD_REASONS = {
    "credential.error": (
        "The connected account could not be used. Reconnect it to continue."
    ),
    "credential.identity_mismatch": (
        "The connected account no longer matches the one this channel is set "
        "up to publish to."
    ),
    "publication.reconciliation_required": (
        "Publishing stopped because the result was uncertain. It is being "
        "checked before anything else is posted."
    ),
    "publication.abandoned": (
        "Publishing was abandoned for this video. Nothing further will be "
        "posted."
    ),
    "budget.monthly_exceeded": (
        "This project reached its monthly budget. Raise it or wait for the "
        "next cycle to continue."
    ),
    "budget.item_overrun": (
        "This video reached its cost limit and stopped before spending more."
    ),
}


def stopped_reason(hold_reason: str | None, attempts: int) -> str | None:
    """Why a production is not moving, in words a creator can act on."""
    if hold_reason:
        return _HOLD_REASONS.get(
            hold_reason, "This video is paused and needs attention."
        )
    if attempts:
        return (
            f"This video stopped after {attempts} "
            f"{'attempt' if attempts == 1 else 'attempts'} and needs attention."
        )
    return None
