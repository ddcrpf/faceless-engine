"""Validation for channel-level publication authorization."""

from __future__ import annotations

#: Platforms with both a channel-scoped credential and a registered publisher.
#: Adding a name here without both is how a channel silently publishes nowhere,
#: so keep it in step with `engine.workers.publishing.PUBLISHERS`.
SUPPORTED_PLATFORMS = ("youtube", "instagram")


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
    unsupported = sorted(set(platforms) - set(SUPPORTED_PLATFORMS))
    if unsupported:
        raise PlatformConfigurationError(
            f"platform is not available: {', '.join(unsupported)}"
        )
    return platforms
