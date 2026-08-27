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


def sample_examples(
    project_id: str, form_key: str, k: int = 3
) -> list[tuple[int, str]]:
    """Random subset of the few-shot pool, biased toward the target form.

    Always sending the same 4 examples is what causes mode collapse; sampling
    keeps the distribution wide as the pool grows from Gate 2 promotions.
    """
    from sqlalchemy import select

    from engine import schema
    from engine.db import tx

    t = schema.script_examples
    with tx() as conn:
        rows = conn.execute(
            select(t.c.id, t.c.body, t.c.form_key, t.c.weight).where(
                t.c.project_id == project_id, t.c.active.is_(True)
            )
        ).all()
    if not rows:
        return []
    same = [r for r in rows if r.form_key == form_key]
    other = [r for r in rows if r.form_key != form_key]
    picked: list = []
    if same:
        picked += random.sample(same, k=min(1, len(same)))
    remaining = [r for r in same + other if r not in picked]
    n = min(k - len(picked), len(remaining))
    if n > 0:
        picked += random.choices(
            remaining, weights=[float(r.weight) for r in remaining], k=n
        )
    seen, out = set(), []
    for r in picked:
        if r.id not in seen:
            seen.add(r.id)
            out.append((int(r.id), r.body))
    return out
