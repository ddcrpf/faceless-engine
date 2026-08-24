"""Draft a reply for a fetched comment, in the project's configured voice.

Separate from the polling job because this one spends money. Fetching must keep
working when the budget is exhausted, and a polling failure must never cost a
draft.

Nothing here posts. A draft is a proposal for a human to edit, approve or
reject -- the product's whole posture is a human gate on public actions.
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from engine import budget as budget_mod
from engine import cost, prompts, schema
from engine import llm as llm_mod
from engine import niche as niche_mod
from engine.db import tx

log = logging.getLogger(__name__)


def draft_for_channel(channel_id: str, *, llm=None, limit: int = 20) -> int:
    """Draft replies for this channel's undrafted comments, oldest first.

    Oldest-first so a flood of comments degrades into a backlog rather than a
    bill: the cap and the budget both bite before the queue is exhausted.
    """
    llm = llm or llm_mod.default()
    cfg = niche_mod.for_channel(channel_id)
    template = cfg["prompts"].get("comment_reply")
    if not template:
        # Not opting in is not an error. A niche without a reply prompt should
        # not accumulate failures on every run.
        return 0

    c, p, sv = schema.instagram_comments, schema.publications, schema.script_versions
    with tx() as conn:
        pending = conn.execute(
            select(c.c.id, c.c.text, p.c.video_id)
            .select_from(c.join(p, c.c.publication_id == p.c.id))
            .where(p.c.channel_id == channel_id, c.c.state == "fetched")
            .order_by(c.c.posted_at)
            .limit(limit)
        ).all()

    drafted = 0
    for row in pending:
        with tx() as conn:
            decision = budget_mod.may_start_work(conn, channel_id)
        if not decision.allowed:
            log.warning("not drafting on %s: %s", channel_id, decision.reason_code)
            break

        with tx() as conn:
            script = conn.execute(
                select(sv.c.body).where(sv.c.video_id == row.video_id)
                .order_by(sv.c.n.desc()).limit(1)
            ).scalar() or ""

        prompt_version_id = prompts.register(cfg.key, "comment_reply", template)
        prompt = prompts.render(template, comment=row.text, script=script)

        try:
            out = llm.complete(prompt, temperature=0.7)
        except llm_mod.IncompleteResponse as exc:
            # Billed but unusable. Record before continuing, or a billed call
            # that failed to parse disappears from the ledger entirely.
            with tx() as conn:
                cost.record_completion(
                    conn, channel_id=channel_id, kind="comment_reply",
                    out=exc.completion,
                    detail=f"{exc.completion.model} (incomplete)",
                )
            log.exception("draft failed for comment %s", row.id)
            continue

        # Before parsing: the provider has already been paid.
        with tx() as conn:
            cost.record_completion(
                conn, channel_id=channel_id, kind="comment_reply", out=out,
            )

        try:
            reply = str(out.json()["reply"]).strip()
        except (ValueError, KeyError, TypeError):
            log.exception("unparseable draft for comment %s", row.id)
            continue
        if not reply:
            continue

        with tx() as conn:
            conn.execute(c.update().where(c.c.id == row.id).values(
                state="drafted", draft_reply=reply,
                draft_cost_cents=out.cost_cents,
                prompt_version_id=prompt_version_id,
            ))
        drafted += 1
    return drafted
