"""Dashboard. Streamlit on purpose: audience of one.

Run:  streamlit run ui/app.py

Board tab is a Kanban view across all channels — columns are pipeline stages,
cards are individual videos labeled with their channel.

Gate 2 shows the script being reviewed alongside the last five approved
skeletons. Template-ness is only visible across scripts, never within one.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections import defaultdict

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


# ── Kanban board layout ───────────────────────────────────────────────────────

# Each entry: (display_name, [State, ...], has_gate_in_col)
KANBAN_COLS = [
    ("Topics",        [State.TOPIC_PROPOSED],                                           True),
    ("Writing",       [State.TOPIC_APPROVED, State.SCRIPTING, State.FACT_CHECKING],     False),
    ("Script Review", [State.SCRIPT_REVIEW, State.SCRIPT_REVISING],                     True),
    ("Ready",         [State.SCRIPT_APPROVED],                                          False),
    ("Production",    [State.VOICING, State.VOICE_REVIEW,
                       State.VISUALIZING, State.RENDERING],                             True),
    ("Render Review", [State.RENDER_REVIEW],                                            True),
    ("Published",     [State.SCHEDULED, State.PUBLISHING, State.PUBLISHED,
                       State.TAKEDOWN_REQUESTED, State.TAKEN_DOWN],                     False),
    ("Failed",        [State.FAILED],                                                   False),
]

_GATE_STATE_VALUES = {s.value for s in GATES}

# ── Channel color assignment ──────────────────────────────────────────────────

_PALETTE = [
    "#E53E3E", "#DD6B20", "#38A169", "#3182CE",
    "#805AD5", "#D69E2E", "#00B5D8", "#D53F8C",
]

_PLATFORM_META = {
    "youtube":   ("YT", "#FF0000"),
    "instagram": ("IG", "#C13584"),
    "tiktok":    ("TT", "#010101"),
}


def _channel_color(channel_id: str) -> str:
    return _PALETTE[int(hashlib.md5(channel_id.encode()).hexdigest(), 16) % len(_PALETTE)]


def _platform_tags_html(platform_accounts: dict | None) -> str:
    if not platform_accounts:
        return ""
    parts = []
    for platform in platform_accounts:
        tag, color = _PLATFORM_META.get(platform, (platform[:2].upper(), "#666"))
        parts.append(
            f'<span style="background:{color};color:#fff;border-radius:3px;'
            f'padding:1px 5px;font-size:10px;font-weight:700;margin-right:2px">{tag}</span>'
        )
    return "".join(parts)


# ── Data loading ──────────────────────────────────────────────────────────────

def _load_channels() -> dict[str, dict]:
    c = schema.channels
    with tx() as conn:
        rows = conn.execute(select(c)).all()
    return {r.id: dict(r._mapping) for r in rows}


def _all_active_videos() -> list:
    """All non-terminal videos with topic + channel joined in."""
    v, t, c = schema.videos, schema.topics, schema.channels
    skip = {State.TOPIC_REJECTED.value, State.KILLED.value}
    with tx() as conn:
        return conn.execute(
            select(
                v.c.id, v.c.state, v.c.form_key, v.c.channel_id,
                v.c.updated_at,
                t.c.title,
                c.c.display_name.label("channel_name"),
                c.c.platform_accounts,
            )
            .select_from(
                v.join(t, v.c.topic_id == t.c.id)
                 .join(c, v.c.channel_id == c.c.id)
            )
            .where(v.c.state.notin_(skip))
            .order_by(v.c.updated_at.desc())
        ).all()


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


# ── Tabs ──────────────────────────────────────────────────────────────────────

tab_board, tab_g1, tab_g2, tab_g25, tab_g3, tab_metrics, tab_ops = st.tabs(
    ["Board", "Gate 1 · Topics", "Gate 2 · Scripts", "Gate 2.5 · Voice",
     "Gate 3 · Renders", "Metrics", "Ops"]
)

# ── Board (Kanban) ────────────────────────────────────────────────────────────

with tab_board:
    channels_data = _load_channels()

    # Channel legend at the top
    if channels_data:
        st.markdown("**Channels**")
        legend_cols = st.columns(max(len(channels_data), 1))
        for col, (cid, ch) in zip(legend_cols, channels_data.items(), strict=False):
            color = _channel_color(cid)
            platforms = " · ".join((ch.get("platform_accounts") or {}).keys()) or "—"
            col.markdown(
                f'<div style="border-left:4px solid {color};padding:4px 10px;'
                f'border-radius:4px;margin-bottom:4px">'
                f'<strong>{ch["display_name"]}</strong><br>'
                f'<small style="opacity:.65">{ch["niche_key"]}&nbsp;·&nbsp;{platforms}</small>'
                f'</div>',
                unsafe_allow_html=True,
            )
        st.markdown("---")

    all_videos = _all_active_videos()
    by_state: dict[str, list] = defaultdict(list)
    for row in all_videos:
        by_state[row.state].append(row)

    total = len(all_videos)
    pending_gates = sum(len(by_state.get(s.value, [])) for s in GATES)
    st.caption(
        f"{total} active video{'s' if total != 1 else ''} across pipeline"
        + (f" · **{pending_gates} awaiting your review**" if pending_gates else "")
    )

    board_cols = st.columns(len(KANBAN_COLS))
    for col, (col_name, states, _col_has_gate) in zip(board_cols, KANBAN_COLS, strict=False):
        videos_here = []
        for s in states:
            videos_here.extend(by_state.get(s.value, []))

        count = len(videos_here)
        waiting = sum(1 for v in videos_here if v.state in _GATE_STATE_VALUES)

        header = f"⚑ {col_name}" if waiting else col_name
        col.markdown(f"**{header}**")
        col.caption(
            f"{count} video{'s' if count != 1 else ''}"
            + (f" · {waiting} waiting" if waiting else "")
        )

        for v in videos_here:
            color = _channel_color(v.channel_id)
            plat_html = _platform_tags_html(v.platform_accounts)
            title = v.title[:48] + "…" if len(v.title) > 48 else v.title
            state_label = v.state.replace("_", " ")
            gate_prefix = '<b style="font-size:11px">⚑</b>&nbsp;'
            gate_html = gate_prefix if v.state in _GATE_STATE_VALUES else ""

            col.markdown(
                f'<div style="border-left:4px solid {color};padding:6px 8px;'
                f'border-radius:0 4px 4px 0;margin-bottom:6px">'
                f'{gate_html}'
                f'<span style="font-size:12px;font-weight:600;line-height:1.3">{title}</span><br>'
                f'<span style="font-size:11px;opacity:.75">{v.channel_name}</span>'
                f'&nbsp;{plat_html}<br>'
                f'<code style="font-size:10px">{v.form_key}</code>'
                f'&nbsp;<span style="font-size:10px;opacity:.5">{state_label}</span>'
                f'</div>',
                unsafe_allow_html=True,
            )

# ── Gate 1: Topics ────────────────────────────────────────────────────────────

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

# ── Gate 2: Scripts ───────────────────────────────────────────────────────────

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

# ── Gate 2.5: Voice ───────────────────────────────────────────────────────────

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

# ── Gate 3: Renders ───────────────────────────────────────────────────────────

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

# ── Metrics ───────────────────────────────────────────────────────────────────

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

# ── Ops ───────────────────────────────────────────────────────────────────────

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
