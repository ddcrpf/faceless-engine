# Faceless Engine

Faceless Engine is an end-to-end AI video director, editor, quality harness, and
publisher being built first for Hindi and Hinglish creators on YouTube and
Instagram.

The product direction is broader than the current production baseline. Read
`DESIGN.md` for the intended product and `UI_DESIGN.md` for the target
experience.

**Status:** work in progress. The pipeline, API and UI are built and covered by
an offline test suite (backend and frontend), but the engine has not been
proven on real audience results, and the media path is still basic (see
below). Treat it as an engineering project, not a finished product.

## Tech stack

- Backend: Python 3.11+, FastAPI, SQLAlchemy Core, Alembic
- Database: PostgreSQL (SQLite for local development and tests)
- Frontend: React 18, TypeScript, Vite, Material UI, Tailwind
- Providers: Anthropic (scripts and fact-checking), ElevenLabs (narration),
  Replicate Flux (stills), FFmpeg (rendering), YouTube Data API and the
  Instagram Graph API (publishing), S3-compatible object storage
- Tests and tooling: pytest, Ruff, Vitest

## Current repository

The repository currently provides:

- invitation-only Google authentication;
- projects, memberships, social-account connections, and enabled streams;
- encrypted channel-scoped YouTube and Instagram credentials;
- verified account identity in project APIs;
- a database-backed production state machine with guarded worker leases;
- topic, script, independent fact-check, narration, visual, rendering, review,
  scheduling, and publishing stages;
- append-only script and creative-profile versions;
- layered creative configuration with item-level effective-config pinning;
- cost controls, Instagram analytics snapshots, and safe system health;
- durable YouTube and Instagram publication operations and reconciliation;
- a FastAPI backend and React frontend.

The current media path still relies mainly on generated stills and deterministic
Ken Burns rendering. The existing frontend is transitional. Neither represents
the final AI-video director/editor experience described in the product docs.

A comments backend exists from an earlier implementation phase. It is not part
of the visible product direction and should not be added to navigation or normal
creator workflows.

## Documentation

| Document | Purpose |
|---|---|
| `DESIGN.md` | Durable product intent |
| `UI_DESIGN.md` | Experience and visual direction |
| `AGENTS.md` | Engineering-agent guidance and production invariants |
| `ALIGNMENT.md` | Current branch status and next work |
| `MEMORY.md` | Small set of stable repository facts |
| `deploy/README.md` | Deployment and release guidance |
| `docs/runbooks/` | Operator procedures for live account and publication work |

The only retained dated specification is for the active creative-profiles
branch. Completed implementation plans remain available in Git history.

## Local setup

Requirements:

- Python 3.11 or newer
- Node.js 20 or newer
- FFmpeg

Copy `.env.example` to `.env` and fill in only what you need. Every provider
key is blank by default, and nothing calls a paid API unless `ENGINE_LIVE=1` is
set.

Install Python dependencies:

```bash
make setup
```

Run the API with local development authentication:

```bash
AUTH_MODE=dev make ui
```

In another terminal, run the frontend:

```bash
cd frontend
npm install
npm run dev
```

Vite serves the frontend on its local development port and proxies `/api` to
`http://localhost:8000`.

The zero-cost demo exercises the current legacy production path with canned
provider responses:

```bash
make demo
```

It is useful for pipeline verification, not as a demonstration of the target
video quality.

## Verification

```bash
make test
make lint
cd frontend
npm test
npm run build
```

Backend tests are offline by default. To include PostgreSQL locking and
concurrency tests, provide a disposable database:

```bash
TEST_POSTGRES_URL=postgresql+psycopg://... make test
```

Never point concurrency tests at production.

## Architecture map

```text
api/
  app.py                 FastAPI application and React SPA hosting
  auth.py                Google sign-in and session handling
  project_access.py      Membership isolation
  routes/                Product and operations APIs

engine/
  pipeline.py            Claims, leases, transitions, retries, and tick
  states.py              Current explicit production states
  profiles/              Versioned creative configuration and resolution
  workers/               Production-stage workers
  platforms/             YouTube and Instagram adapters
  renderers/             Current deterministic render boundary
  publications.py        Durable publication lifecycle
  reconciliation.py      Ambiguous-outcome recovery
  schema.py              SQLAlchemy Core schema

frontend/src/
  pages/                 Current React product surfaces
  components/            Shell and UI components
  lib/api.ts             Typed backend client
  theme.ts               Current application theme

alembic/                 Database migrations
deploy/                  Container and local Compose definitions
docs/runbooks/           Live operator procedures
tests/                   Offline and optional PostgreSQL evidence
```

## Creative configuration

Creative profiles in `engine/profiles/` are the source of truth. Profiles are
versioned and layered across workspace, project, stream, and item scopes. A
video pins the resolved configuration it uses so later profile edits cannot
change work already in progress.

`engine profiles-import-yaml` is a one-time migration bridge for legacy
channels. Do not use YAML to configure or seed a new project.

## Production safety

- Paid provider calls require an explicit live-spend configuration.
- Credentials are encrypted and scoped to one channel and platform.
- API responses expose safe status and identity projections, never secrets.
- Worker completion is fenced by a lease token.
- Ambiguous publishing outcomes reconcile before another upload is attempted.
- Production migrations run before the API starts.
- Deployment and live provider operations require explicit authorization.

See `docs/runbooks/publication-reconciliation.md` for publication incidents and
`deploy/README.md` for release checks.

## License

MIT. See `LICENSE`.
