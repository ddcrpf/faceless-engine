.PHONY: setup demo ui test lint ddl clean fresh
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

ui: setup
	$(VENV)/bin/streamlit run ui/app.py

test: setup
	$(PY) -m pytest -q

lint: setup
	$(VENV)/bin/ruff check --exclude build .

ddl: setup
	$(PY) scripts/dump_ddl.py

clean:
	rm -rf .pytest_cache .ruff_cache **/__pycache__ __pycache__

# Wipe the local database and re-seed from scratch.
fresh:
	rm -f local.db
	$(MAKE) demo
