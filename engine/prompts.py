"""Prompt version registry.

Prompt bodies come from the project's resolved creative profile. On use they
are hashed and recorded here,
and the id is stamped on whatever they produced. Without this the Gate 2
feedback loop is unattributable: you cannot answer "did the change I made in
March actually help".
"""

from __future__ import annotations

import hashlib

from sqlalchemy import select

from engine import schema
from engine.db import tx


def content_hash(body: str) -> str:
    return hashlib.sha256(body.strip().encode("utf-8")).hexdigest()[:16]


def register(project_id: str, kind: str, body: str, note: str | None = None) -> int:
    """Idempotent: same body in the same project -> same id."""
    h = content_hash(body)
    t = schema.prompt_versions
    with tx() as conn:
        row = conn.execute(
            select(t.c.id).where(
                t.c.project_id == project_id, t.c.kind == kind, t.c.content_hash == h
            )
        ).first()
        if row:
            return int(row[0])
        res = conn.execute(
            t.insert().values(
                project_id=project_id, kind=kind, content_hash=h, body=body, note=note
            )
        )
        return int(res.inserted_primary_key[0])


def render(template: str, **vars_) -> str:
    """Deliberately dumb {placeholder} substitution. No Jinja, no logic in
    prompts -- if a prompt needs branching, that is a signal it should be two
    prompts or a config field."""
    out = template
    for k, v in vars_.items():
        out = out.replace("{" + k + "}", str(v))
    return out
