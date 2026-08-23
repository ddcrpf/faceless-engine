"""What this system spends, recorded once, in one place.

Before this, `videos.cost_cents` was incremented by exactly one worker -- the
fact-checker. Every other worker wrote its cost to its own artifact row and
never rolled it up, so the per-video figure on all four gate screens showed a
few cents out of a real ~$1. It was wrong in the reassuring direction, which is
the worst direction for a number you are about to build budget caps on.

`record()` is the only way spend enters the system. It writes the ledger row and
updates the cache on `videos` in the same transaction, so the two cannot drift.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select

from engine import schema
from engine.llm import WEB_SEARCH_CENTS

log = logging.getLogger(__name__)

# Recognised so a typo shows up as a lint-able constant rather than a silent
# new category in the ledger.
KINDS = frozenset({"topic", "script", "factcheck", "voice", "image", "render", "shot_plan"})


def record_completion(
    conn,
    *,
    channel_id: str,
    kind: str,
    out,
    video_id: str | None = None,
    detail: str | None = None,
    provider: str = "anthropic",
) -> None:
    """Record one LLM call's spend. Call this BEFORE parsing the response.

    The provider bills the moment it answers. Every worker used to record
    after `out.json()`, so a malformed or truncated response was charged for
    and left no row here -- and the two failure modes that produce unparseable
    text (a cut-off response, an unfinished server-tool loop) are exactly the
    expensive ones, because they burn a full retrieval pass before giving up.

    Web search bills separately from tokens, so it gets its own attributable
    row rather than being folded into the token cost. `record` no-ops at zero,
    so a search-free call writes nothing extra.
    """
    record(
        conn, channel_id=channel_id, video_id=video_id, kind=kind,
        provider=provider, cents=out.cost_cents, detail=detail or out.model,
        input_tokens=out.input_tokens, output_tokens=out.output_tokens,
        model=out.model,
    )
    record(
        conn, channel_id=channel_id, video_id=video_id, kind=kind,
        provider=provider,
        cents=out.web_searches * WEB_SEARCH_CENTS,
        detail=f"web_search:{out.web_searches}",
    )


def record(
    conn,
    *,
    channel_id: str,
    kind: str,
    provider: str,
    cents: float,
    video_id: str | None = None,
    detail: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    model: str | None = None,
) -> None:
    """Record one spend event and keep videos.cost_cents in sync.

    `video_id` is optional: topic-batch spend belongs to a channel before any
    video exists, and some of those topics are rejected. The money was still
    spent.

    `input_tokens`/`output_tokens`/`model` are optional: they only exist for
    LLM calls. Non-LLM spend (voice, image, render) leaves them null.
    """
    if kind not in KINDS:
        log.warning("unrecognised cost kind %r (recording anyway)", kind)
    if cents < 0:
        raise ValueError(f"negative cost {cents} for {kind}/{provider}")
    if cents == 0:
        return

    conn.execute(
        schema.cost_events.insert().values(
            channel_id=channel_id, video_id=video_id, kind=kind,
            provider=provider, cents=float(cents), detail=detail,
            input_tokens=input_tokens, output_tokens=output_tokens, model=model,
        )
    )
    if video_id is not None:
        v = schema.videos
        conn.execute(
            v.update()
            .where(v.c.id == video_id)
            .values(cost_cents=func.coalesce(v.c.cost_cents, 0.0) + float(cents))
        )

    detect_item_overrun(conn, channel_id=channel_id, video_id=video_id)


def detect_item_overrun(conn, *, channel_id: str, video_id: str | None) -> None:
    """Flag a video that has cost more than an item is supposed to.

    Detection, not prevention: by the time a cost row exists the provider has
    already been paid. It deliberately does not raise -- the caller is usually
    mid-transaction committing the artifact this money bought, and aborting
    that would lose the artifact while keeping the charge.

    Channel-level spend is not checked here. That is `may_start_work`'s job,
    asked before work starts rather than after it has been billed.

    Public (not `_`-prefixed) so `pipeline.py`'s own spend paths can call the
    same insert-and-dedupe logic instead of re-implementing it.
    """
    if video_id is None:
        return

    try:
        # engine.budget imports engine.cost, so importing it at module scope
        # here would be a cycle. Deferred to call time instead.
        from engine import budget as budget_mod

        limits = budget_mod.resolve_limits(conn, channel_id)
        spent = round(video_total(conn, video_id))
        if spent < limits.item_cents:
            return

        o = schema.budget_overruns
        already = conn.execute(
            select(o.c.id).where(o.c.video_id == video_id, o.c.kind == "item").limit(1)
        ).first()
        if already is not None:
            return

        log.warning(
            "item overrun: %s spent %dc against a %dc ceiling", video_id, spent,
            limits.item_cents,
        )
        conn.execute(
            o.insert().values(
                channel_id=channel_id, video_id=video_id, kind="item",
                limit_cents=limits.item_cents, spent_cents=spent,
            )
        )
    except Exception:  # noqa: BLE001 - detection must never cost the caller their commit
        log.exception("item overrun detection failed for video %s; spend was still recorded",
                       video_id)


def video_total(conn, video_id: str) -> float:
    """Sum the ledger for one video. The authority; videos.cost_cents is a cache."""
    return float(
        conn.execute(
            select(func.coalesce(func.sum(schema.cost_events.c.cents), 0.0)).where(
                schema.cost_events.c.video_id == video_id
            )
        ).scalar_one()
    )


def channel_total(conn, channel_id: str, *, since=None) -> float:
    """Sum the ledger for one channel, optionally from a date.

    This is what a per-channel budget cap will read.
    """
    q = select(func.coalesce(func.sum(schema.cost_events.c.cents), 0.0)).where(
        schema.cost_events.c.channel_id == channel_id
    )
    if since is not None:
        q = q.where(schema.cost_events.c.created_at >= since)
    return float(conn.execute(q).scalar_one())
