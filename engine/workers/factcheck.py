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

from engine import approval_policy, cost, profiles, prompts, schema
from engine import llm as llm_mod
from engine import production_authorization as authz
from engine import production_units as units
from engine.briefs import estimate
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

    cfg = profiles.resolve(video_id)
    body = cfg["prompts"]["factcheck"]
    prompts.register(cfg.project_id, "factcheck", body)
    prompt = prompts.render(body, script=latest.body)

    # Give this one web search; a fact-checker without retrieval is a vibes check.
    # Retrieval is also why the output budget is four times the shim default:
    # web-search tool blocks are billed as output alongside the claims, and
    # every claim carries evidence plus a sources array. At the default the
    # response came back cut mid-string. 16000 is the ceiling that stays
    # comfortably inside the SDK's non-streaming request timeout.
    #
    # Retrieval also decides for itself how many continuations to run and how
    # much text to bring back, so no token count bounds this pass. The enforced
    # unit is its spend: the transport stops before the request that would
    # cross the ceiling, and that ceiling is what was authorized below.
    with authz.enforcing(video_id, stage="factcheck"):
        units.enforce_prompt_bytes(
            prompt, units.FACTCHECK_MAX_PROMPT_BYTES, unit="factcheck_prompt_bytes"
        )
        units.enforce_script_length(
            latest.body, units.enforced_script_characters(cfg.raw)
        )
    ceiling = estimate.factcheck_pass_cents(cfg)
    authz.authorize(video_id, stage="factcheck", high_incremental_cents=ceiling)

    try:
        out = llm.complete(
            prompt,
            temperature=0.0,
            max_tokens=units.FACTCHECK_MAX_OUTPUT_TOKENS,
            tools=cfg.get("factcheck_tools"),
            max_input_bytes=units.FACTCHECK_MAX_INPUT_BYTES,
            max_spend_cents=ceiling,
        )
    except llm_mod.IncompleteResponse as exc:
        # Billed but unusable. Record before re-raising, or a retrieval-heavy
        # attempt disappears from the ledger entirely.
        with tx() as conn:
            cost.record_completion(
                conn, channel_id=channel_id, video_id=video_id, kind="factcheck",
                out=exc.completion, detail=f"{exc.completion.model} (incomplete)",
            )
        raise

    # Before parsing: the spend is already incurred, and unparseable text is
    # exactly the case that used to vanish from the ledger.
    with tx() as conn:
        cost.record_completion(
            conn, channel_id=channel_id, video_id=video_id, kind="factcheck", out=out,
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
        # Always lands at Gate 2 -- the checker advises, you decide.
        transition(conn, claim, State.SCRIPT_REVIEW)
        # The one checkpoint with a judge behind it. An automatic policy may
        # act on this evidence; anything else parks for a person.
        approval_policy.maybe_auto_advance(
            conn, video_id, "script",
            {
                "claims_checked": len(claims),
                "blocking_claims": sum(
                    1 for c in claims if c.get("verdict") in BLOCKING_VERDICTS
                ),
            },
        )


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
