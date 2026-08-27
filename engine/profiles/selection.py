"""Form rotation.

Moved from engine/niche.py unchanged in behaviour. This is the anti-template
mechanism: consecutive videos must not share a structure.
"""

from __future__ import annotations

import random

from engine.profiles.config import EffectiveConfig


def pick_form(cfg: EffectiveConfig, recent_form_keys: list[str]) -> str:
    """Choose a structural form, avoiding the recent window.

    `form_cooldown` is how many videos must pass before a form may repeat.
    """
    cooldown = int(cfg["review"].get("form_cooldown", 4))
    blocked = set(recent_form_keys[:cooldown])
    pool = [f for f in cfg.forms if f["key"] not in blocked]
    if not pool:  # cooldown longer than the form list; fall back to least-recent
        pool = [f for f in cfg.forms if f["key"] != (recent_form_keys[:1] or [None])[0]]
    weights = [float(f.get("weight", 1.0)) for f in pool]
    return random.choices(pool, weights=weights, k=1)[0]["key"]
