"""Fact-check gate. Not in the original brief; the top quality risk in a
history niche.

Two rules that make this work:
  1. Separate context from the writer. A model grading its own script rates
     everything "supported". Pass only the script text, no drafting context.
  2. One row per claim, not a blob -- so Gate 2 renders a checklist and you can
     later ask which topics produce the most unsupported claims.
"""

from __future__ import annotations

from sqlalchemy import desc, select

from engine import cost, prompts, schema
from engine import llm as llm_mod
from engine import niche as niche_mod
from engine.db import tx
from engine.pipeline import WorkClaim, transition, worker
from engine.states import State

BLOCKING_VERDICTS = {"unsupported", "disputed"}


@worker(State.FACT_CHECKING)
def check(claim: WorkClaim, *, llm=None) -> None:
    video_id = claim.video_id
    llm = llm or llm_mod.default()
    sv, v = schema.script_versions, schema.videos
    with tx() as conn:
        channel_id = conn.execute(
            select(v.c.channel_id).where(v.c.id == video_id)
        ).scalar_one()
        latest = conn.execute(
            select(sv.c.id, sv.c.body).where(sv.c.video_id == video_id)
            .order_by(desc(sv.c.n)).limit(1)
        ).one()

    cfg = niche_mod.for_channel(channel_id)
    body = cfg["prompts"]["factcheck"]
    prompts.register(cfg.key, "factcheck", body)
    prompt = prompts.render(body, script=latest.body)

    # Give this one web search; a fact-checker without retrieval is a vibes check.
    # Retrieval is also why the output budget is four times the shim default:
    # web-search tool blocks are billed as output alongside the claims, and
    # every claim carries evidence plus a sources array. At the default the
    # response came back cut mid-string. 16000 is the ceiling that stays
    # comfortably inside the SDK's non-streaming request timeout.
    out = llm.complete(
        prompt,
        temperature=0.0,
        max_tokens=16000,
        tools=cfg.get("factcheck_tools"),
    )
    parsed = out.json()
    claims = parsed.get("claims", parsed) if isinstance(parsed, dict) else parsed

    with tx() as conn:
        for c in claims:
            conn.execute(
                schema.fact_checks.insert().values(
                    script_version_id=int(latest.id),
                    claim=c["claim"],
                    verdict=c["verdict"],
                    confidence=c.get("confidence"),
                    evidence=c.get("evidence"),
                    sources=c.get("sources"),
                )
            )
        cost.record(
            conn, channel_id=channel_id, video_id=video_id,
            kind="factcheck", provider="anthropic", cents=out.cost_cents,
            detail=out.model,
            input_tokens=out.input_tokens, output_tokens=out.output_tokens, model=out.model,
        )
        # Anthropic bills web search separately from tokens. Its own event
        # (rather than folded into the row above) so it's attributable --
        # record() no-ops when out.web_searches is 0, so a search-free
        # fact-check writes nothing extra.
        cost.record(
            conn, channel_id=channel_id, video_id=video_id,
            kind="factcheck", provider="anthropic",
            cents=out.web_searches * llm_mod.WEB_SEARCH_CENTS,
            detail=f"web_search:{out.web_searches}",
        )
        # Always lands at Gate 2 -- the checker advises, you decide.
        transition(conn, claim, State.SCRIPT_REVIEW)


def summary(script_version_id: int) -> dict[str, int]:
    fc = schema.fact_checks
    with tx() as conn:
        rows = conn.execute(
            select(fc.c.verdict).where(fc.c.script_version_id == script_version_id)
        ).all()
    counts: dict[str, int] = {}
    for (verdict,) in rows:
        counts[verdict] = counts.get(verdict, 0) + 1
    return counts


def blocking_count(script_version_id: int) -> int:
    return sum(
        n for k, n in summary(script_version_id).items() if k in BLOCKING_VERDICTS
    )
