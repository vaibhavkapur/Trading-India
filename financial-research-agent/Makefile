# Indian Financial Research Agent: offline, deterministic, synthetic-data targets.
# Every target except `setup`, `lock` and `audit` runs without network access.

PYTHON ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
PY := PYTHONPATH=src $(BIN)/python
WHEELHOUSE ?=
PIP_SOURCE := $(if $(WHEELHOUSE),--no-index --find-links $(WHEELHOUSE),)

-include .env
export

.PHONY: setup lint format test integration-test security fixture-check demo report ci \
        ingest serve fixtures contracts lock audit clean

setup: $(VENV)/.installed

$(VENV)/.installed: requirements.lock
	test -x $(BIN)/python || $(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --disable-pip-version-check --only-binary=:all: $(PIP_SOURCE) -r requirements.lock
	touch $@

lint: setup
	$(BIN)/ruff check src tests scripts
	$(BIN)/ruff format --check src tests scripts

format: setup
	$(BIN)/ruff check --fix src tests scripts
	$(BIN)/ruff format src tests scripts

test: setup
	$(PY) -m pytest tests/unit tests/contract

integration-test: setup
	$(PY) -m pytest tests/integration tests/scenarios

security: setup
	$(BIN)/python scripts/security_scan.py --self-test
	$(BIN)/python scripts/security_scan.py

fixture-check: setup
	$(BIN)/python scripts/generate_fixtures.py --check
	$(BIN)/python scripts/export_contracts.py --check

demo: setup
	$(PY) -m research_agent demo

report: setup
	$(PY) -m research_agent report

ci: fixture-check lint test integration-test security demo report

# --- local use ---------------------------------------------------------------------------------

ingest: setup
	$(PY) -m research_agent ingest

serve: setup
	$(PY) -m research_agent serve

fixtures: setup
	$(BIN)/python scripts/generate_fixtures.py

contracts: setup
	$(BIN)/python scripts/export_contracts.py

# --- needs network -----------------------------------------------------------------------------

lock: setup
	$(BIN)/python -m pip freeze --exclude-editable

# The audit tool lives in its own environment so that it cannot change the locked one.
audit:
	test -x build/audit-venv/bin/python || $(PYTHON) -m venv build/audit-venv
	build/audit-venv/bin/python -m pip install --disable-pip-version-check --quiet pip-audit
	build/audit-venv/bin/pip-audit --strict --no-deps --disable-pip --cache-dir build/audit-cache -r requirements.lock

clean:
	rm -rf .state .pytest_cache .ruff_cache build
	find . -name __pycache__ -not -path './$(VENV)/*' -prune -exec rm -rf {} +
