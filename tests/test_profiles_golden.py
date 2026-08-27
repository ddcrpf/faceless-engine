"""Characterization of the live creative config.

Captured against niches/history-animation/niche.yaml while the YAML is still
the source of truth. Its whole purpose is to fail if the move into versioned
database profiles changes what the pipeline actually runs on.
"""

from __future__ import annotations

import json
import pathlib

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "history_animation_golden.json"

# Project identity, not creative configuration. These live on the project row
# after the migration, so they are not part of the compared config.
IDENTITY_KEYS = ("niche_key", "display_name")


def creative_only(raw: dict) -> dict:
    return {k: v for k, v in raw.items() if k not in IDENTITY_KEYS}


def test_live_yaml_matches_golden():
    from engine import niche

    cfg = niche.load("history-animation")
    assert creative_only(cfg.raw) == json.loads(GOLDEN.read_text(encoding="utf-8"))
