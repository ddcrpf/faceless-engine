# Deploy

Target: one small VPS (Hetzner CX22 class, ~€4/mo). Nothing runs 24/7 except
Postgres and the Streamlit process.

**Don't deploy yet if you haven't made videos by hand.** DESIGN.md §2 argues the
build order, and a deployed script-drafting tool is not more useful than a local
one. This exists so the step is trivial when you get there.

## Docker (recommended)

```bash
cd deploy
cp ../.env.example .env
echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" >> .env
$EDITOR .env                       # ANTHROPIC_API_KEY at minimum

docker compose up -d --build
docker compose exec app python -m engine.cli init \
    --channel hist-en --niche history-animation
```

The API uses invitation-only Google sign-in. Configure these private-beta
environment variables in the deployment secret store; do not commit values:

```text
AUTH_MODE
GOOGLE_OAUTH_CLIENT_ID
GOOGLE_OAUTH_CLIENT_SECRET
GOOGLE_OAUTH_REDIRECT_URI
SECRET_KEY
FRONTEND_ORIGINS
```

`FRONTEND_ORIGINS` is a comma-separated exact-origin list for CORS, defaulting to
`http://localhost:5173`. Sessions are cookies, so a wildcard origin with
credentials is not an option — name the deployed frontend origin explicitly.

`AUTH_MODE=dev` is refused unless the database is SQLite and `ENVIRONMENT` is
local/development/test. It creates a documented `dev-user` and must never reach
Northflank.

Turning an existing single-operator deployment into the private beta is a
sequenced operation, not a redeploy: see
[`docs/runbooks/private-beta-bootstrap.md`](../docs/runbooks/private-beta-bootstrap.md).
Migration `e2c4d6f8a1b3` creates one project per existing channel but
deliberately creates **no** memberships, so nobody can read a migrated project
until `engine private-beta-bootstrap-user` and
`engine private-beta-assign-legacy-projects` have been run for each owner.

Dashboard is bound to `127.0.0.1:8501` on purpose. Reach it one of two ways:

```bash
ssh -L 8501:localhost:8501 you@your-box      # tunnel, zero setup
# or install Tailscale on the box and use the tailnet address
```

Do not publish 8501 to `0.0.0.0`. Anyone who finds it can approve and kill your
videos.

Weekly topic batch:

```cron
0 9 * * 1  cd /srv/faceless-engine/deploy && docker compose exec -T app \
             python -m engine.cli propose --channel hist-en -n 10
```

## No Docker

```bash
sudo -u postgres createdb engine
python3 -m venv .venv && .venv/bin/pip install -e ".[prod]"
export DATABASE_URL=postgresql+psycopg://...
.venv/bin/python -m engine.cli init --channel hist-en --niche history-animation
```

Then cron instead of the ticker container:

```cron
* * * * *  cd /srv/faceless-engine && .venv/bin/python -m engine.cli tick --limit 5
0 9 * * 1  cd /srv/faceless-engine && .venv/bin/python -m engine.cli propose --channel hist-en -n 10
```

One minute is generous for ~2 transitions/hour.

## Supabase instead of self-hosted Postgres

Set `DATABASE_URL` to the Supabase connection string and drop the `db` service
from the compose file. Free tier is ample at this size. Run
`migrations/001_init.sql` in the SQL editor, or just let `engine init` create
the tables — the pgvector additions at the bottom of that file are the only
Postgres-specific part.

## Backups

The irreplaceable table is `script_versions` — it's your Gate 2 corpus and the
only thing here you can't regenerate. Everything else is derived or cheap.

```cron
0 3 * * *  docker compose exec -T db pg_dump -U postgres engine | \
             gzip > /backups/engine-$(date +\%F).sql.gz
```

## Operational gotchas

### Lease-aware ticker processes

Run one ticker class per process, or a comma-separated subset such as
`TICK_WORK_CLASS=fast,media,publish`. `render` is reserved for the one-shot render job and must
not be included in the always-on production ticker.
Every process gets a unique `TICKER_ID` from its hostname plus a random suffix unless one is
provided explicitly. Fast work leases last 5 minutes, media and render leases 60 minutes, and
publishing leases 30 minutes. Long workers renew before external side effects; after a crash,
another worker may reclaim work only after the lease expires. Repeatedly killing a live paid
worker can consume provider spend before its result is recorded, so let it finish or pause its
channel first.

### Burst render job

`python -m engine.render_job` validates the schema and worker registry, claims at most one
`RENDERING` video, runs it through the normal pipeline worker, and exits. For local Compose use:

```bash
docker compose --profile render run --rm renderer
```

In production, schedule the same command as a Northflank cron job once per minute. Give the job
1 dedicated vCPU, 2 GB memory, and enough ephemeral storage for intermediate clips. PostgreSQL
row locks and leases make overlapping scheduled invocations safe: an invocation that finds no
render work exits successfully without incrementing a video's attempts.

Inspect active leases without reading any credentials:

```sql
SELECT id, channel_id, state, leased_by, lease_expires_at, attempts
FROM videos
WHERE lease_token IS NOT NULL
ORDER BY lease_expires_at;
```

Do not enable ticker replicas until the PostgreSQL concurrency tests pass for the deployed image.

### Encrypted channel credentials

The API and publish ticker require these restricted secrets:

```text
CREDENTIAL_KEYS_JSON
CREDENTIAL_ACTIVE_KEY_VERSION
YOUTUBE_OAUTH_REDIRECT_URI
```

Use one 32-byte base64 key per version, for example
`{"v1":"<base64-key>"}`. The publish ticker needs them for uploads. Fast and media tickers must
not receive these variables. The database stores only AES-GCM ciphertext, a nonce, and the key
version.

Since private-beta authentication landed, the API needs these keys for **every authenticated
request**, not just channel onboarding: session verification builds the same cipher. A missing or
malformed `CREDENTIAL_KEYS_JSON` on the API service is a full outage rather than a degraded
credential screen. Verify it before enabling `AUTH_MODE=private_beta`.

First-channel cutover:

1. Pause the channel and deploy the migration plus credential-key configuration.
2. Import the existing OAuth values once with `engine credentials-import-youtube`.
3. Invoke the channel verify endpoint and confirm the returned YouTube account ID.
4. Remove `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, and `YT_REFRESH_TOKEN` from Northflank.
5. Run `engine preflight --channel <id>` and resolve every blocking result.
6. Resume the channel from the Channels screen.

Rollback by pausing the channel and restoring the previous application image. Never export or
print decrypted credentials from the database. Keep the old key version configured until every
credential row has been rotated successfully and the new image has been proven.

- **Instagram long-lived tokens expire at 60 days.** Whatever refreshes them
  must alert on failure — the failure mode is silent until a post doesn't go up.
- **YouTube Data API**: 10k units/day, upload costs 1600 → ~6 uploads/day.
- The `Ops` tab in the dashboard lists failed videos and recent worker runs.
  That's your monitoring until it isn't enough.
