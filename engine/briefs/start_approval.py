"""Closed creator approval policy resolved conservatively at start."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine.briefs.validation import BriefProblem

_CHECKPOINTS = ("script", "voice", "render")
_BEHAVIORS = frozenset({"human", "conditional", "trusted"})
_CONSERVATIVE_DEFAULT = {checkpoint: "human" for checkpoint in _CHECKPOINTS}


def resolve_approval_policy(
    override: Mapping[str, Any] | None,
) -> tuple[dict[str, str], BriefProblem | None]:
    """Return a complete policy, defaulting every omitted checkpoint to human."""
    if override is None:
        return dict(_CONSERVATIVE_DEFAULT), None
    if not isinstance(override, Mapping) or any(
        key not in _CHECKPOINTS
        or not isinstance(value, str)
        or value not in _BEHAVIORS
        for key, value in override.items()
    ):
        return dict(_CONSERVATIVE_DEFAULT), _invalid_policy()
    effective = dict(_CONSERVATIVE_DEFAULT)
    effective.update(override)
    return effective, None


def _invalid_policy() -> BriefProblem:
    return BriefProblem(
        code="approval.policy_invalid",
        field="approval_policy",
        message="Approval settings need attention before starting.",
        recovery="Review approvals",
    )


__all__ = ["resolve_approval_policy"]
