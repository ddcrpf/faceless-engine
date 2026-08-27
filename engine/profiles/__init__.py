"""Versioned creative profiles.

Replaces engine/niche.py. Configuration is resolved through
workspace -> project -> stream -> item and pinned to the item that ran on it,
so a video published in June still explains itself after five profile edits.
"""

from __future__ import annotations

from engine.profiles.config import EffectiveConfig, ProfileError, canonical_hash

__all__ = ["EffectiveConfig", "ProfileError", "canonical_hash"]
