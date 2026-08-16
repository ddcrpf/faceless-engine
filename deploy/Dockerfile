FROM python:3.12-slim

# ffmpeg is here for the render worker you haven't written yet. Drop it if you
# end up going the Remotion route (DESIGN.md Part 2).
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg fonts-inter \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY engine ./engine
RUN pip install --no-cache-dir -e ".[prod]"

COPY alembic.ini ./
COPY alembic ./alembic
COPY niches ./niches
COPY scripts ./scripts
COPY migrations ./migrations

ENV PYTHONUNBUFFERED=1

# Proves the DB is reachable AND that migrations have been applied. A ticker
# whose loop has wedged still passes this -- a real liveness signal needs a
# heartbeat from the loop itself, which is Phase 6 work.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "from engine import db; db.assert_schema_ready()" || exit 1

CMD ["python", "-m", "engine.ticker"]
