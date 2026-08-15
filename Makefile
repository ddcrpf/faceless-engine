.PHONY: setup demo ui test lint migrate migration clean fresh
VENV := .venv
PY   := $(VENV)/bin/python
PIP  := $(VENV)/bin/pip

$(VENV)/bin/activate:
	python3 -m venv $(VENV)
	$(PIP) install -q --upgrade pip
	$(PIP) install -q -e ".[dev,prod]"

setup: $(VENV)/bin/activate
	@echo "ready. next:  make demo  then  make ui"

# Zero-cost end-to-end. No API key. Populates Gate 1 and Gate 2 with real rows.
demo: setup
	$(PY) -m engine.cli demo

# Serves the built React frontend from frontend/dist plus the API on :8000.
# Run `cd frontend && npm run build` first, or `npm run dev` for hot reload.
ui: setup
	$(PY) -m uvicorn api.app:app --port 8000

test: setup
	$(PY) -m pytest -q

lint: setup
	$(VENV)/bin/ruff check --exclude build .

# Apply pending migrations. New database: this creates everything.
# Existing database already at head: use `alembic stamp head` instead.
migrate: setup
	$(VENV)/bin/alembic upgrade head

# Autogenerate a migration after editing engine/schema.py. Always read the
# generated file before committing -- autogenerate misses some changes.
migration: setup
	$(VENV)/bin/alembic revision --autogenerate -m "$(m)"

clean:
	rm -rf .pytest_cache .ruff_cache **/__pycache__ __pycache__

# Wipe the local database and re-seed from scratch.
fresh:
	rm -f local.db
	$(MAKE) demo
