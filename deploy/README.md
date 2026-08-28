# Deployment

Faceless Engine currently targets the existing Northflank environment with
PostgreSQL, a FastAPI/React service, class-specific workers, object storage, and
a separate render workload.

The files in this directory also support a local or self-hosted Docker Compose
environment. Compose is not a statement of the final product architecture.

## Images and processes

| File or process | Responsibility |
|---|---|
| `Dockerfile.api` | Builds the React frontend, installs the API runtime, and serves both from FastAPI |
| `entrypoint-api.sh` | Applies Alembic migrations before starting the API |
| `Dockerfile` | Worker and render runtime |
| `engine.ticker` with `fast` | Topic, script, fact-check, and lightweight transitions |
| `engine.ticker` with `media` | Narration and current visual generation |
| `engine.render_job` | Claims rendering work in a higher-memory process |
| `engine.ticker` with `publish` | YouTube and Instagram publication work |

Only one deployment process should apply migrations. The API entrypoint owns
that responsibility; workers wait for the schema to be ready.

## Health

- `GET /healthz` is an unauthenticated liveness probe. It intentionally returns
  only a minimal status.
- `GET /api/system-health` is authenticated and reports safe API, database, and
  visible worker-activity status.
- Worker container health verifies database reachability and schema readiness.

Do not replace the liveness probe with an authenticated product endpoint.

## Configuration

Use `.env.example` as the inventory of runtime variable names. Secret values
belong only in the restricted deployment secret group.

Important boundaries:

- `AUTH_MODE=private_beta` is required outside local SQLite development.
- Google OAuth redirect URIs must match the deployed HTTPS routes exactly.
- `FRONTEND_ORIGINS` contains explicit trusted origins; cookie authentication
  cannot use a wildcard origin.
- `CREDENTIAL_KEYS_JSON` and its active version are available only to services
  that must encrypt or decrypt channel credentials.
- YouTube and Instagram runtime workers use encrypted channel-scoped
  credentials. Process-global platform tokens are legacy import inputs, not the
  product credential model.
- `ENGINE_LIVE` is the explicit paid-provider switch.
- Object-storage public URLs must be reachable by Instagram when it fetches a
  Reel for publishing.

Never print, paste, or commit secret values while diagnosing a deployment.

## Release verification

Before deploying:

```bash
make test
make lint
cd frontend
npm test
npm run build
```

For changes to claims, leases, migrations, credentials, publications, or
reconciliation, also run the relevant disposable-PostgreSQL tests. SQLite
cannot prove PostgreSQL locking behavior.

Review generated migrations before release. A migration that cannot safely
attribute legacy rows must abort rather than delete or orphan them.

After deploying:

1. Confirm the API migration completed.
2. Confirm `/healthz` is healthy.
3. Sign in and verify `/system-health`.
4. Verify project membership isolation.
5. Verify the displayed YouTube and Instagram account identities.
6. Confirm each worker class is healthy.
7. Check for held, failed, or reconciliation-required publications.
8. Run a paid or public provider smoke only when explicitly authorized.

Offline tests and container health are not evidence that a real provider action
succeeded.

## Local Docker Compose

Copy the example environment file and supply local values without committing it:

```bash
cd deploy
cp ../.env.example .env
docker compose up --build
```

The Compose API binds to loopback. Keep it behind a trusted local connection.
Use the `render` profile only when intentionally running the render job:

```bash
docker compose --profile render run --rm renderer
```

Do not use the local Compose database as a substitute for a production backup or
as a target for production rollback experiments.

## Rollback

Prefer rolling the application image back while preserving the production
database and append-oriented evidence. Do not run an Alembic downgrade against
production unless that exact reverse migration has been separately reviewed and
authorized.

Publication attempts, reconciliation evidence, credential history, worker
claims, script versions, and creative-profile versions must not be deleted to
make a rollback appear clean.
