#!/bin/sh
# Apply migrations, then serve. In that order, always.
#
# Continuous deployment ships master on every push, and nothing applied
# migrations. On 2026-08-23 the cost-controls code deployed without its
# `budget_overruns` migration: the ticker's assert_schema_ready() correctly
# refused to boot and the pipeline stopped for a day.
#
# Only the API does this. Two services upgrading concurrently is a race, and
# the ticker already has assert_schema_ready() in its healthcheck -- it stays
# unhealthy until the schema is ready, then boots on its own. No ordering
# configuration is needed between the two services.
#
# `set -e` is the point: a failed migration must stop the container rather
# than serve an application against a schema that does not match it.
set -e

echo "entrypoint: applying migrations"
alembic upgrade head
echo "entrypoint: migrations at head, starting api"

exec uvicorn api.app:app --host 0.0.0.0 --port 8000
