"""Gate 1 feeder: propose a weekly batch of topic candidates.

Niche-agnostic. Everything specific comes from the config resolved by
channel_id. Two things here are not in the original brief and matter:
  - form rotation, so consecutive videos are not structurally identical
  - dedupe against every prior topic, so you do not re-propose the same thing
"""

from __future__ import annotations

import math
import uuid

from sqlalchemy import desc, select

from engine import budget as budget_mod
from engine import cost, profiles, prompts, schema
from engine import llm as llm_mod
from engine.db import tx
from engine.pipeline import recent_form_keys
from engine.states import State

DEDUPE_THRESHOLD = 0.85


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    num = sum(x * y for x, y in zip(a, b, strict=False))
    da = math.sqrt(sum(x * x for x in a))
    db = math.sqrt(sum(y * y for y in b))
    return num / (da * db) if da and db else 0.0


def _prior_embeddings(conn, channel_id: str) -> list[tuple[str, list[float]]]:
    t = schema.topics
    rows = conn.execute(
        select(t.c.title, t.c.embedding_json).where(t.c.channel_id == channel_id)
    ).all()
    return [(r[0], r[1]) for r in rows if r[1]]


def propose_batch(channel_id: str, n: int = 10, *, llm=None, embed=None) -> str:
    """Generate a candidate batch and park it at Gate 1. Returns batch_id.

    `embed` is injected so this runs in tests without an embeddings provider.
    In prod, swap the storage for a pgvector column and do the dedupe in SQL.
    """
    # Before anything else, including resolving config: a batch is itself a
    # paid call and the start of a week of downstream spend.
    with tx() as conn:
        decision = budget_mod.may_start_work(conn, channel_id)
    if not decision.allowed:
        raise budget_mod.BudgetExceeded(decision)

    llm = llm or llm_mod.default()
    cfg = profiles.resolve_for_channel(channel_id)

    recent = recent_form_keys(channel_id, n=20)
    forms = [profiles.pick_form(cfg, recent[i:]) for i in range(n)]

    prompt_body = cfg["prompts"]["topic"]
    pv_id = prompts.register(cfg.project_id, "topic", prompt_body)

    # Breadth first: over-generate cheaply, then rank. Diversity comes from
    # volume; judgment comes from the ranker.
    oversample = max(n * 4, 40)
    prompt = prompts.render(
        prompt_body,
        n=oversample,
        forms="\n".join(
            f"- {f['key']}: {f['description']}" for f in cfg.forms
        ),
        recent_titles="\n".join(f"- {t}" for t in _recent_titles(channel_id, 40)) or "(none yet)",
    )
    try:
        out = llm.complete(prompt, temperature=1.0, max_tokens=8000)
    except llm_mod.IncompleteResponse as exc:
        # No video exists yet, so this spend belongs to the channel. It was
        # still spent.
        with tx() as conn:
            cost.record_completion(
                conn, channel_id=channel_id, kind="topic", out=exc.completion,
                detail=f"{exc.completion.model} (incomplete)",
            )
        raise
    try:
        candidates = out.json()
    except ValueError:
        # The batch row below carries the useful detail (batch id, kept count)
        # and only exists on the happy path, so the unparseable case records
        # here instead of duplicating it.
        with tx() as conn:
            cost.record_completion(
                conn, channel_id=channel_id, kind="topic", out=out,
                detail=f"{out.model} (unparseable)",
            )
        raise
    if isinstance(candidates, dict):
        candidates = candidates.get("topics", [])

    batch_id = f"b_{uuid.uuid4().hex[:10]}"
    kept = 0
    with tx() as conn:
        # Pin every item in this batch to the config resolved right now. Editing
        # the profile later must not change what these videos ran on.
        cfg_version_id = profiles.pin(conn, channel_id)
        priors = _prior_embeddings(conn, channel_id)
        for _i, c in enumerate(candidates):
            if kept >= n:
                break
            title = (c.get("title") or "").strip()
            if not title:
                continue

            vec = embed(title) if embed else None
            score = max((cosine(vec, p) for _, p in priors), default=0.0) if vec else 0.0
            if score >= DEDUPE_THRESHOLD:
                continue  # already covered this ground

            topic_id = f"t_{uuid.uuid4().hex[:10]}"
            form_key = c.get("form_key") or forms[kept % len(forms)]
            conn.execute(
                schema.topics.insert().values(
                    id=topic_id, channel_id=channel_id, batch_id=batch_id,
                    title=title, angle=c.get("angle", ""), why_now=c.get("why_now"),
                    form_key=form_key, embedding_json=vec, dedupe_score=score,
                    rank_score=c.get("score"), prompt_version_id=pv_id,
                    cost_cents=out.cost_cents / max(len(candidates), 1),
                )
            )
            # A topic candidate IS a video at topic_proposed. One object, one
            # board, no separate "candidate" lifecycle to reconcile later.
            conn.execute(
                schema.videos.insert().values(
                    id=f"v_{uuid.uuid4().hex[:10]}", channel_id=channel_id,
                    topic_id=topic_id, state=State.TOPIC_PROPOSED.value,
                    form_key=form_key, effective_config_id=cfg_version_id,
                    cost_cents=0.0,
                )
            )
            if vec:
                priors.append((title, vec))
            kept += 1

        # One event for the whole batch, attributed to the channel with no
        # video_id: the call is made before any video exists, and topics that
        # get rejected at Gate 1 never become one. The money was still spent.
        cost.record(
            conn, channel_id=channel_id, kind="topic", provider="anthropic",
            cents=out.cost_cents, detail=f"batch {batch_id} ({kept} kept)",
            input_tokens=out.input_tokens, output_tokens=out.output_tokens, model=out.model,
        )
    return batch_id


def _recent_titles(channel_id: str, n: int) -> list[str]:
    t = schema.topics
    with tx() as conn:
        rows = conn.execute(
            select(t.c.title).where(t.c.channel_id == channel_id)
            .order_by(desc(t.c.created_at)).limit(n)
        ).all()
    return [r[0] for r in rows]
