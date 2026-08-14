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

Dashboard is bound to `127.0.0.1:8501` on purpose — **it has no authentication**,
because the audience is one person. Reach it one of two ways:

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

- **Instagram long-lived tokens expire at 60 days.** Whatever refreshes them
  must alert on failure — the failure mode is silent until a post doesn't go up.
- **YouTube Data API**: 10k units/day, upload costs 1600 → ~6 uploads/day.
- The `Ops` tab in the dashboard lists failed videos and recent worker runs.
  That's your monitoring until it isn't enough.
