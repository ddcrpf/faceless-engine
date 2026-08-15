"""Validation for channel-level publication authorization."""

from __future__ import annotations


class PlatformConfigurationError(ValueError):
    pass


def validate_enabled_platforms(cfg, requested: list[str] | None) -> list[str]:
    if requested is None:
        raise PlatformConfigurationError("enabled platforms must be a list")
    platforms = list(requested)
    if not platforms:
        raise PlatformConfigurationError("enabled platforms must not be empty")
    if len(platforms) != len(set(platforms)):
        raise PlatformConfigurationError("enabled platforms must not contain duplicates")
    declared = set(cfg["publish"].get("platforms", []))
    undeclared = sorted(set(platforms) - declared)
    if undeclared:
        raise PlatformConfigurationError(
            f"platform is not declared by niche: {', '.join(undeclared)}"
        )
    if "instagram" in platforms:
        raise PlatformConfigurationError(
            "instagram publishing is not available until its channel-scoped "
            "credential and publication-operation adapter is implemented"
        )
    unsupported = sorted(set(platforms) - {"youtube"})
    if unsupported:
        raise PlatformConfigurationError(
            f"platform is not available: {', '.join(unsupported)}"
        )
    return platforms
