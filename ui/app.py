"""Dashboard. Streamlit on purpose: audience of one.

Run:  streamlit run ui/app.py

The one non-obvious design choice is in the Gate 2 view: it shows the script
being reviewed ALONGSIDE the skeletons of the last five approved scripts.
Template-ness is only visible across scripts, never within one -- you can
approve fifteen individually-excellent scripts that are all the same shape and
be exactly the channel YouTube's inauthentic-content policy describes.
"""

from __future__ import annotations

import os
import time

import streamlit as st
from sqlalchemy import desc, select

from engine import pipeline, schema, storage
from engine.db import tx
from engine.states import GATES, State
from engine.workers import factcheck
from engine.workers import script as script_worker

# Bridge Streamlit secrets into os.environ so db.py / llm.py can read them.
# On Northflank/Docker the secret group injects env vars directly — no secrets.toml needed.
try:
    for _k, _v in st.secrets.items():
        if isinstance(_v, str):
            os.environ.setdefault(_k, _v)
except Exception:
    pass

st.set_page_config(page_title="Engine", layout="wide")

_password = os.environ.get("DASHBOARD_PASSWORD", "")
if _password:
    def _check_password() -> bool:
        if st.session_state.get("_auth"):
            return True
        pw = st.text_input("Password", type="password")
        if st.button("Enter"):
            if pw == _password:
                st.session_state["_auth"] = True
                st.rerun()
            else:
                st.error("Wrong password.")
        return False

    if not _check_password():
        st.stop()

BOARD_ORDER = [
    State.TOPIC_PROPOSED, State.SCRIPTING, State.FACT_CHECKING,
    State.SCRIPT_REVIEW, State.SCRIPT_REVISING, State.SCRIPT_APPROVED,
    State.VOICING, State.VOICE_REVIEW, State.VISUALIZING, State.RENDERING,
    State.RENDER_REVIEW, State.SCHEDULED, State.PUBLISHED, State.FAILED,
]


def _videos_in(state: State):
    v, t = schema.videos, schema.topics
    with tx() as conn:
        return conn.execute(
            select(v.c.id, v.c.form_key, v.c.cost_cents, v.c.created_at,
                   t.c.title, t.c.angle, t.c.why_now)
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(v.c.state == state.value)
            .order_by(v.c.created_at)
        ).all()


def _latest_script(video_id: str):
    sv = schema.script_versions
    with tx() as conn:
        return conn.execute(
            select(sv).where(sv.c.video_id == video_id)
            .order_by(desc(sv.c.n)).limit(1)
        ).first()


def _recent_approved_skeletons(limit: int = 5):
    """The variety check. Hook + beats + form for recently approved scripts."""
    v, sv, t = schema.videos, schema.script_versions, schema.topics
    with tx() as conn:
        vids = conn.execute(
            select(v.c.id, v.c.form_key, t.c.title)
            .select_from(v.join(t, v.c.topic_id == t.c.id))
            .where(v.c.state.notin_([
                State.TOPIC_PROPOSED.value, State.SCRIPTING.value,
                State.FACT_CHECKING.value, State.SCRIPT_REVIEW.value,
                State.TOPIC_REJECTED.value, State.KILLED.value,
            ]))
            .order_by(desc(v.c.updated_at)).limit(limit)
        ).all()
        out = []
        for row in vids:
            s = conn.execute(
                select(sv.c.hook, sv.c.beats, sv.c.word_count)
                .where(sv.c.video_id == row.id).order_by(desc(sv.c.n)).limit(1)
            ).first()
            out.append((row, s))
    return out


# --------------------------------------------------------------------------
tab_board, tab_g1, tab_g2, tab_g25, tab_g3, tab_metrics, tab_ops = st.tabs(
    ["Board", "Gate 1 · Topics", "Gate 2 · Scripts", "Gate 2.5 · Voice",
     "Gate 3 · Renders", "Metrics", "Ops"]
)

with tab_board:
    counts = pipeline.board()
    cols = st.columns(len(BOARD_ORDER))
    for col, state in zip(cols, BOARD_ORDER, strict=True):
        n = counts[state.value]
        label = state.value.replace("_", " ")
        if state in GATES and n:
            col.metric(f"⚑ {label}", n)
        else:
            col.metric(label, n)
    st.caption("Gate columns marked ⚑ are waiting on you.")

with tab_g1:
    rows = _videos_in(State.TOPIC_PROPOSED)
    st.write(f"**{len(rows)} candidates awaiting review**")
    if rows:
        forms = {}
        for r in rows:
            forms[r.form_key] = forms.get(r.form_key, 0) + 1
        st.caption("Form spread in this batch: " +
                   ", ".join(f"{k} ×{v}" for k, v in sorted(forms.items())))
    for r in rows:
        with st.container(border=True):
            st.markdown(f"**{r.title}**  ·  `{r.form_key}`")
            st.write(r.angle)
            if r.why_now:
                st.caption(r.why_now)
            c1, c2, c3 = st.columns([1, 1, 6])
            if c1.button("Approve", key=f"a{r.id}"):
                pipeline.gate_action(r.id, "approve")
                st.rerun()
            if c2.button("Reject", key=f"r{r.id}"):
                pipeline.gate_action(r.id, "reject")
                st.rerun()

with tab_g2:
    rows = _videos_in(State.SCRIPT_REVIEW)
    st.write(f"**{len(rows)} scripts awaiting review** — this is the quality lever")

    if rows:
        with st.expander("Variety check: last 5 approved skeletons", expanded=True):
            for row, sk in _recent_approved_skeletons():
                beats = ", ".join(sk.beats or []) if sk and sk.beats else "—"
                st.markdown(
                    f"`{row.form_key}` · **{row.title}** — "
                    f"_{(sk.hook if sk else '') or '—'}_  \n"
                    f"<span style='opacity:.6;font-size:.85em'>{beats}</span>",
                    unsafe_allow_html=True,
                )
            st.caption(
                "If the script below has the same shape as three of these, "
                "send it back regardless of how good it is."
            )

    for r in rows:
        sv = _latest_script(r.id)
        if sv is None:
            continue
        st.session_state.setdefault(f"t{r.id}", time.time())
        with st.container(border=True):
            st.markdown(f"### {r.title}")
            st.caption(f"`{r.form_key}` · v{sv.n} · {sv.source} · "
                       f"{sv.word_count}w ≈ {sv.est_duration_s}s")

            left, right = st.columns([3, 2])
            with left:
                edited = st.text_area(
                    "Script", value=sv.body, height=340, key=f"s{r.id}"
                )
                note = st.text_input("Note (what you changed and why)", key=f"n{r.id}")

            with right:
                st.markdown("**Fact check**")
                fc = schema.fact_checks
                with tx() as conn:
                    claims = conn.execute(
                        select(fc.c.claim, fc.c.verdict, fc.c.evidence, fc.c.sources)
                        .where(fc.c.script_version_id == sv.id)
                    ).all()
                if not claims:
                    st.caption("no claims extracted")
                icon = {"supported": "✅", "disputed": "⚠️",
                        "unsupported": "❌", "unverifiable": "•"}
                for c in claims:
                    with st.expander(f"{icon.get(c.verdict,'?')} {c.claim[:80]}"):
                        st.write(c.evidence or "—")
                        for s in (c.sources or []):
                            st.caption(s)
                blocking = factcheck.blocking_count(int(sv.id))
                if blocking:
                    st.error(f"{blocking} claim(s) disputed or unsupported")

            c1, c2, c3, _ = st.columns([1, 1, 1, 5])
            if c1.button("Approve", key=f"ga{r.id}"):
                secs = int(time.time() - st.session_state[f"t{r.id}"])
                changed = edited.strip() != sv.body.strip()
                pipeline.gate_action(
                    r.id, "approve", note=note, seconds=secs,
                    edited_script=edited if changed else None,
                )
                if changed:
                    # Mechanism (b): your edit joins the few-shot pool and takes
                    # effect on the very next generation. No prompt engineering.
                    script_worker.promote_to_examples(r.id)
                st.rerun()
            if c2.button("Send back", key=f"gr{r.id}"):
                secs = int(time.time() - st.session_state[f"t{r.id}"])
                pipeline.gate_action(r.id, "revise", note=note, seconds=secs,
                                     edited_script=edited)
                st.rerun()
            if c3.button("Kill", key=f"gk{r.id}"):
                pipeline.gate_action(r.id, "kill", note=note)
                st.rerun()

with tab_g25:
    rows = _videos_in(State.VOICE_REVIEW)
    st.write(f"**{len(rows)} recordings awaiting review** — listen before image costs")
    for r in rows:
        a = schema.assets
        with tx() as conn:
            voice = conn.execute(
                select(a.c.uri).where(a.c.video_id == r.id, a.c.kind == "voice")
                .order_by(desc(a.c.created_at)).limit(1)
            ).first()
        with st.container(border=True):
            st.markdown(f"**{r.title}**  ·  `{r.form_key}`")
            if voice:
                try:
                    audio_url = storage.presigned_url(voice[0])
                    st.audio(audio_url)
                except Exception:
                    st.code(voice[0])
            else:
                st.caption("no voice asset found")
            c1, c2 = st.columns([1, 1])
            if c1.button("Approve", key=f"va{r.id}"):
                pipeline.gate_action(r.id, "approve")
                st.rerun()
            if c2.button("Re-voice", key=f"vr{r.id}"):
                pipeline.gate_action(r.id, "re_voice")
                st.rerun()

with tab_g3:
    rows = _videos_in(State.RENDER_REVIEW)
    if not rows:
        st.caption("Nothing here. Gate 3 is off by default "
                   "(`review.gate3_required: false`).")
    for r in rows:
        with st.container(border=True):
            st.markdown(f"**{r.title}**")
            a = schema.assets
            with tx() as conn:
                render = conn.execute(
                    select(a.c.uri).where(a.c.video_id == r.id, a.c.kind == "render")
                    .order_by(desc(a.c.created_at)).limit(1)
                ).first()
            if render:
                try:
                    video_url = storage.presigned_url(render[0])
                    st.video(video_url)
                except Exception:
                    st.code(render[0])
            c1, c2, c3, c4, c5 = st.columns([1, 1, 1, 1, 1])
            if c1.button("Ship it", key=f"s3{r.id}"):
                pipeline.gate_action(r.id, "approve")
                st.rerun()
            if c2.button("Re-render", key=f"rr{r.id}"):
                pipeline.gate_action(r.id, "re_render")
                st.rerun()
            if c3.button("Re-visualize", key=f"rv{r.id}"):
                pipeline.gate_action(r.id, "re_visualize")
                st.rerun()
            if c4.button("Re-voice", key=f"rvx{r.id}"):
                pipeline.gate_action(r.id, "re_voice")
                st.rerun()
            if c5.button("Back to script", key=f"b3{r.id}"):
                pipeline.gate_action(r.id, "revise")
                st.rerun()

with tab_metrics:
    st.caption(
        "Deliberately a table, not a significance test. At ~7 videos/week, "
        "between-video variance in short-form views swamps any hook-level "
        "effect; testing for significance here fits noise. CTR against "
        "impressions is the exception — it has a large denominator."
    )
    p, m, t, v = (schema.publications, schema.metric_snapshots,
                  schema.topics, schema.videos)
    with tx() as conn:
        rows = conn.execute(
            select(t.c.title, v.c.form_key, p.c.platform, p.c.url,
                   p.c.variant_key, m.c.horizon, m.c.views, m.c.ctr,
                   m.c.avg_view_pct, p.c.published_at)
            .select_from(
                m.join(p, m.c.publication_id == p.c.id)
                 .join(v, p.c.video_id == v.c.id)
                 .join(t, v.c.topic_id == t.c.id)
            ).order_by(desc(p.c.published_at)).limit(200)
        ).all()
    if rows:
        st.dataframe([dict(r._mapping) for r in rows], width='stretch')
    else:
        st.caption("No metrics yet.")

with tab_ops:
    v = schema.videos
    with tx() as conn:
        failed = conn.execute(
            select(v.c.id, v.c.state_before_failure, v.c.attempts, v.c.last_error)
            .where(v.c.state == State.FAILED.value)
        ).all()
        runs = conn.execute(
            select(schema.worker_runs).order_by(desc(schema.worker_runs.c.started_at))
            .limit(50)
        ).all()
    st.subheader("Failed")
    for f in failed:
        with st.container(border=True):
            st.markdown(f"`{f.id}` stuck at **{f.state_before_failure}** "
                        f"after {f.attempts} attempts")
            st.code(f.last_error or "")
            if st.button("Retry", key=f"rt{f.id}"):
                with tx() as conn:
                    pipeline.retry(conn, f.id)
                st.rerun()
    st.subheader("Recent worker runs")
    st.dataframe([dict(r._mapping) for r in runs], width='stretch')
