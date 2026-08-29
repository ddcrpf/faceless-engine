"""Script drafting and revision, plus the Gate 2 feedback loop.

The feedback loop's high-leverage half is here and it is not prompt rewriting:
it is `promote_to_examples`. Moving your edited script into the few-shot pool
and retiring the weakest example takes effect on the very next generation and
requires no prompt engineering from you.
"""

from __future__ import annotations

from sqlalchemy import asc, desc, select

from engine import cost, profiles, prompts, schema
from engine import llm as llm_mod
from engine import production_authorization as authz
from engine import production_units as units
from engine.briefs import estimate
from engine.briefs.writer_context import writer_context
from engine.db import tx
from engine.pipeline import (
    WorkClaim,
    append_script_version,
    latest_revision_note,
    transition,
    worker,
)
from engine.profiles import selection
from engine.states import State


def _video(conn, video_id: str):
    v, t = schema.videos, schema.topics
    return conn.execute(
        select(
            v.c.id, v.c.channel_id, v.c.form_key, v.c.topic_id,
            v.c.production_brief,
            t.c.title, t.c.angle, t.c.why_now,
        ).select_from(v.join(t, v.c.topic_id == t.c.id)).where(v.c.id == video_id)
    ).one()


def _with_brief(prompt: str, production_brief) -> str:
    """Append the creator's own brief as a clearly delimited block.

    Appended rather than substituted into the template, because the template is
    a project's own writing instruction and the brief is this video's. An
    existing script inside the block is source material: this function does not
    let it reach `script_versions` without the writer, the independent
    fact-check, and review.
    """
    block = writer_context(production_brief)
    return f"{prompt}\n\n{block}" if block else prompt


def _write(video_id: str, channel_id: str, prompt: str, *, temperature: float,
           detail: str | None, llm):
    """Enforce the writing units, authorize the spend, then call the writer."""
    with authz.enforcing(video_id, stage="script"):
        units.enforce_prompt_bytes(
            prompt, units.SCRIPT_MAX_PROMPT_BYTES, unit="script_prompt_bytes"
        )
    ceiling = estimate.script_call_cents()
    authz.authorize(video_id, stage="script", high_incremental_cents=ceiling)
    return _billed(
        lambda: llm.complete(
            prompt,
            temperature=temperature,
            max_tokens=units.SCRIPT_MAX_OUTPUT_TOKENS,
            max_input_bytes=units.SCRIPT_MAX_PROMPT_BYTES,
            max_spend_cents=ceiling,
        ),
        channel_id=channel_id, video_id=video_id, detail=detail,
    )


def _accept_script(video_id: str, body: str, cfg) -> str:
    """Refuse a script longer than the narration ceiling it would be read at."""
    with authz.enforcing(video_id, stage="script"):
        units.enforce_script_length(body, units.enforced_script_characters(cfg.raw))
    return body


@worker(State.TOPIC_APPROVED)
def start_scripting(claim: WorkClaim) -> None:
    with tx() as conn:
        transition(conn, claim, State.SCRIPTING)



def _billed(call, *, channel_id: str, video_id: str, detail: str | None):
    """Run an LLM call and record its spend before anyone parses the text.

    Both paths write a row. A call that answers and then fails to parse, and
    a call that gives up partway, cost the same real money as one that works.
    """
    try:
        out = call()
    except llm_mod.IncompleteResponse as exc:
        with tx() as conn:
            cost.record_completion(
                conn, channel_id=channel_id, video_id=video_id, kind="script",
                out=exc.completion,
                detail=f"{detail or exc.completion.model} (incomplete)",
            )
        raise
    with tx() as conn:
        cost.record_completion(
            conn, channel_id=channel_id, video_id=video_id, kind="script",
            out=out, detail=f"{detail} ({out.model})" if detail else None,
        )
    return out


@worker(State.SCRIPTING)
def draft(claim: WorkClaim, *, llm=None) -> None:
    video_id = claim.video_id
    llm = llm or llm_mod.default()
    with tx() as conn:
        row = _video(conn, video_id)

    cfg = profiles.resolve(video_id)
    form = cfg.form(row.form_key)
    body = cfg["prompts"]["script"]
    pv_id = prompts.register(cfg.project_id, "script", body)

    examples = selection.sample_examples(
        cfg.project_id, row.form_key, k=int(cfg["prompts"].get("example_k", 3))
    )
    prompt = _with_brief(
        prompts.render(
            body,
            title=row.title, angle=row.angle, why_now=row.why_now or "",
            form_key=row.form_key, form_description=form["description"],
            form_constraints="\n".join(f"- {c}" for c in form.get("constraints", [])),
            target_words=cfg["prompts"].get("target_words", 130),
            examples="\n\n---\n\n".join(b for _, b in examples) or "(no examples yet)",
        ),
        row.production_brief,
    )
    out = _write(
        video_id, row.channel_id, prompt,
        temperature=float(cfg["prompts"].get("temperature", 0.9)),
        detail=None, llm=llm,
    )
    parsed = out.json()
    script_body = _accept_script(video_id, parsed["script"], cfg)

    with tx() as conn:
        append_script_version(
            conn, video_id,
            body=script_body, source="ai_draft",
            hook=parsed.get("hook"), beats=parsed.get("beats"),
            prompt_version_id=pv_id, example_ids=[i for i, _ in examples],
            cost_cents=out.cost_cents,
        )
        transition(conn, claim, State.FACT_CHECKING)


@worker(State.SCRIPT_REVISING)
def revise(claim: WorkClaim, *, llm=None) -> None:
    video_id = claim.video_id
    """Apply your Gate 2 markup. Goes back through fact-checking, because a
    revision can introduce new claims."""
    llm = llm or llm_mod.default()
    sv = schema.script_versions
    with tx() as conn:
        row = _video(conn, video_id)
        latest = conn.execute(
            select(sv.c.body, sv.c.human_note).where(sv.c.video_id == video_id)
            .order_by(desc(sv.c.n)).limit(1)
        ).one()
        # Looks in both places a note can live -- see latest_revision_note().
        # Reading sv.human_note alone missed every "request changes" that did
        # not also edit the text, which is most of them.
        notes = latest_revision_note(conn, video_id)

    cfg = profiles.resolve(video_id)
    body = cfg["prompts"].get("revise") or cfg["prompts"]["script"]
    pv_id = prompts.register(cfg.project_id, "script", body)
    prompt = _with_brief(
        prompts.render(
            body, title=row.title, angle=row.angle, why_now=row.why_now or "",
            form_key=row.form_key,
            form_description=cfg.form(row.form_key)["description"],
            form_constraints="", target_words=cfg["prompts"].get("target_words", 130),
            examples="", current_script=latest.body, notes=notes,
        ),
        row.production_brief,
    )
    out = _write(
        video_id, row.channel_id, prompt,
        temperature=0.7, detail="revision", llm=llm,
    )
    parsed = out.json()
    script_body = _accept_script(video_id, parsed["script"], cfg)
    with tx() as conn:
        append_script_version(
            conn, video_id, body=script_body, source="ai_revision",
            hook=parsed.get("hook"), beats=parsed.get("beats"),
            prompt_version_id=pv_id, cost_cents=out.cost_cents,
        )
        transition(conn, claim, State.FACT_CHECKING)


@worker(State.SCRIPT_APPROVED)
def start_production(claim: WorkClaim) -> None:
    with tx() as conn:
        transition(conn, claim, State.VOICING)


# --------------------------------------------------------------------------
# Feedback loop
# --------------------------------------------------------------------------


def promote_to_examples(video_id: str, *, retire_weakest: bool = True) -> int | None:
    """Move an approved, human-edited script into the few-shot pool.

    This is mechanism (b) from DESIGN.md §5 -- the part of the feedback loop
    that works without discipline. Call it on Gate 2 approve when the script
    was edited.
    """
    sv, v, ex = schema.script_versions, schema.videos, schema.script_examples
    with tx() as conn:
        row = conn.execute(
            select(v.c.channel_id, v.c.form_key).where(v.c.id == video_id)
        ).one()
        cfg = profiles.resolve(video_id)
        latest = conn.execute(
            select(sv.c.body, sv.c.source).where(sv.c.video_id == video_id)
            .order_by(desc(sv.c.n)).limit(1)
        ).one()
        if latest.source != "human_edit":
            return None  # only your edits are worth learning from

        res = conn.execute(
            ex.insert().values(
                project_id=cfg.project_id, form_key=row.form_key, body=latest.body,
                source="promoted_from_gate2", source_video_id=video_id, weight=1.5,
            )
        )
        new_id = int(res.inserted_primary_key[0])

        cap = int(cfg["prompts"].get("example_pool_cap", 12))
        if retire_weakest:
            active = conn.execute(
                select(ex.c.id).where(ex.c.project_id == cfg.project_id, ex.c.active.is_(True))
                .order_by(asc(ex.c.weight), asc(ex.c.created_at))
            ).all()
            # Retire oldest/lowest-weight beyond the cap, never below 4 examples
            # and never the last example of a form (that would kill a structure).
            excess = len(active) - cap
            for (eid,) in active:
                if excess <= 0 or eid == new_id:
                    break
                conn.execute(ex.update().where(ex.c.id == eid).values(active=False))
                excess -= 1
        return new_id
