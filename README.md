# faceless-engine

Semi-automated short-form video production with four human review gates.
Read `DESIGN.md` first — it argues with the brief this was built from, and the
arguments determine what's here.

## What's implemented

| | |
|---|---|
| ✅ | Schema + state machine, gates as states, takedown path |
| ✅ | Niche config in YAML, hash-snapshotted to DB, validated |
| ✅ | Form rotation (anti-template), topic dedupe, Gate 1 batches |
| ✅ | Script drafting + revision, append-only versions, prompt attribution |
| ✅ | Fact-check pass with per-claim rows |
| ✅ | Gate 2 UI with the variety check and the fact-check checklist |
| ✅ | Example-pool promotion (the half of the feedback loop that works) |
| ✅ | Retries, backoff, ops view |
| ✅ | Durable worker leases, stale-worker protection, partitioned tickers |
| ✅ | Encrypted per-channel YouTube credentials and identity-bound publishing |
| ✅ | Crash-safe YouTube publication operations, resumable sessions, and reconciliation queue |
| ✅ | Draft/ready/paused/archived lifecycle with guided channel onboarding |
| ✅ | `--dry-run` / `make demo` — full flow with zero API spend |
| ✅ | Docker compose deploy, Streamlit UI tests that click real buttons |
| ✅ | Voice, visual generation, rendering, and YouTube publishing workers |
| 🔲 | Instagram publishing — disabled until channel-scoped credentials and safe reconciliation exist |
| 🔲 | Metrics poller — build last, it's the least urgent thing in the brief |

Worker states are partitioned into `fast`, `media`, and `publish` classes. Every claim persists a
token and expiry in PostgreSQL; completion is accepted only from the owner of that token.
Only `ready` channels are claimable. Credential failures hold that channel without spending a
video retry, and verified activation clears only credential-related holds.

## Quick start — no API key, no spend

```bash
make setup
make demo      # canned responses; seeds Gate 1 (4 topics) and Gate 2 (2 scripts)
make ui        # http://localhost:8501
```

`make demo` runs the real pipeline against `engine/fixtures.py` instead of a
live model — same code path, same DB writes, zero cost. Click through both
gates and decide whether the review surface is right before you spend anything.

## For real

```bash
export DATABASE_URL=sqlite:///local.db          # postgresql+psycopg://... in prod
export ANTHROPIC_API_KEY=sk-ant-...

python -m engine.cli validate history-animation
python -m engine.cli init --channel hist-en --niche history-animation
python -m engine.cli propose --channel hist-en -n 10     # costs a few cents
streamlit run ui/app.py
python -m engine.cli tick                                 # process-scoped lease owner
```

Every command takes `--dry-run` where it makes sense. Other useful ones:

```bash
python -m engine.cli board                  # kanban counts, gates flagged
python -m engine.cli show <video_id>        # state + every script version
python -m engine.cli gate <id> approve --note "tightened the hook"
python -m engine.cli advance <id> voicing   # manual/operator transition
python -m engine.cli retry <id>             # push a failed video back
make test                                   # offline; paid providers are mocked
TEST_POSTGRES_URL=postgresql+psycopg://... make test  # includes concurrency proofs
```

Deployment (Postgres + API/UI + three class-specific tickers) is in [`deploy/`](deploy/).
`CLAUDE.md` carries the context Claude Code needs to work in here.
Publication incidents and guarded operator actions are documented in
[`docs/runbooks/publication-reconciliation.md`](docs/runbooks/publication-reconciliation.md).

## Cron

```cron
* * * * *  cd /srv/engine && TICK_WORK_CLASS=fast .venv/bin/python -m engine.cli tick --limit 5
0 9 * * 1  cd /srv/engine && .venv/bin/python -m engine.cli propose --channel hist-en -n 10
```

One minute is generous for ~2 transitions/hour. There is no queue, no broker,
and no workflow engine, on purpose — see DESIGN.md Part 2.

## Layout

```
engine/
  states.py      state machine — the gates are states; the board is a GROUP BY
  schema.py      SQLAlchemy Core; runs on SQLite (dev) and Postgres (prod)
  pipeline.py    lease-bearing claims, guarded transitions, retries, tick().
  niche.py       config load/validate/hash/snapshot + form rotation + few-shot sampling
  prompts.py     prompt versioning, so feedback is attributable
  llm.py         provider shim + FakeLLM for tests
  workers/       all generation/distribution workers (niche-agnostic by channel_id)
  renderers/     Renderer ABC — the seam that lets niche #2 be infographics
  fixtures.py    canned responses behind --dry-run / make demo
  ticker.py      strict fast/media/publish foreground loop for containers
niches/
  history-animation/niche.yaml    prompts, forms, voice, visual, render, review
ui/app.py        Streamlit: board, three gates, metrics, ops
deploy/          Dockerfile, docker-compose, deployment notes
CLAUDE.md        context for Claude Code — read before changing architecture
```

## Adding a niche

1. `niches/<key>/niche.yaml` — must define ≥3 structural forms (validated).
2. If it needs a different look, subclass `Renderer` and set `render.renderer`.
3. Create the channel in the Channels onboarding flow, connect its platform identity, pass
   preflight, and activate it.

No worker changes. If you find yourself editing a worker to add a niche, the
seam has leaked — fix the seam.

## Before writing more code

**Hand-make five videos.** No system. Time each step. The `forms` list in the
niche config can't be written honestly until you have.

Instagram publishing does **not** need Meta App Review for an account you own —
run the Meta app in Development Mode with your IG account as an Instagram
Tester. Costs: long-lived tokens expire at 60 days (refresh on cron, and alert
on refresh failure), Business account type, and Meta controls the setting. See
DESIGN.md §10 for the fallbacks and for why hand-posting may be correct in v1
anyway.
