# Factor investing engine - offline, fixture-only targets.
#
# Everything except `setup` and `audit` runs without network access.

PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin
PY     := $(BIN)/python

export PYTHONPATH := src
export TRADING_MODE ?= fixture
export PYTHONHASHSEED := 0
export POLARS_MAX_THREADS ?= 4

FIXTURES := fixtures/synthetic_v1

.PHONY: help setup lint format typecheck test integration-test demo report status health \
        fixtures verify-fixtures assumptions check-assumptions examples secret-scan audit \
        audit-runtime ci clean reset

help:
	@echo "make setup             create $(VENV) and install the pinned dependencies (needs network once)"
	@echo "make lint              ruff lint, ruff format check, mypy, assumptions doc in sync"
	@echo "make test              unit, contract and scenario tests"
	@echo "make integration-test  end-to-end tests over the committed fixture dataset"
	@echo "make demo              milestone walk-through, scenario checks and failure scenarios"
	@echo "make report            export reports/latest/report.json, tables and run metadata"
	@echo "make status | health   last report run status | input and configuration check"
	@echo "make verify-fixtures   regenerate the dataset in memory and compare content hashes"
	@echo "make examples          refresh examples/ from a fresh report run"
	@echo "make secret-scan       offline secret scan of the project tree"
	@echo "make audit-runtime     vulnerability audit of what the engine imports (needs network)"
	@echo "make audit             vulnerability audit of every pinned dependency (needs network)"
	@echo "make ci                everything above that works offline"
	@echo "make clean | reset     remove caches and reports | also remove $(VENV)"

$(PY):
	$(PYTHON) -m venv $(VENV)

setup: $(PY)
	$(PY) -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.lock

lint: check-assumptions
	$(PY) -m ruff check src tests scripts examples
	$(PY) -m ruff format --check src tests scripts examples
	$(PY) -m mypy

typecheck:
	$(PY) -m mypy

format:
	$(PY) -m ruff check --fix src tests scripts examples
	$(PY) -m ruff format src tests scripts examples

test:
	$(PY) -m pytest tests/unit tests/contract tests/scenarios

integration-test:
	$(PY) -m pytest tests/integration

# The demo keeps stderr for warnings and errors only; the report run logs every stage.
demo:
	@FACTOR_ENGINE_LOG_LEVEL=WARNING $(PY) -m factor_engine demo

report:
	@$(PY) -m factor_engine report

status:
	@$(PY) -m factor_engine status

health:
	@$(PY) -m factor_engine health

fixtures:
	$(PY) -m factor_engine generate-fixtures --out $(FIXTURES)

verify-fixtures:
	$(PY) -m factor_engine generate-fixtures --out $(FIXTURES) --check

assumptions:
	$(PY) -m factor_engine assumptions --write docs/assumptions.md

check-assumptions:
	$(PY) -m factor_engine assumptions --check docs/assumptions.md

# Refresh the committed examples from a fresh run (tests fail when they drift).
examples: report
	mkdir -p examples/sample_report
	cp reports/latest/report.json reports/latest/report.md examples/sample_report/
	$(PY) examples/worked_example.py --write

secret-scan:
	@$(PY) scripts/secret_scan.py

# Both audits query the PyPI advisory database, so they need network access. The cache is
# kept inside the project so nothing is written outside it.
AUDIT := $(PY) -m pip_audit --strict --cache-dir build/pip-audit-cache

audit-runtime:
	$(AUDIT) -r requirements-runtime.lock

audit:
	$(AUDIT) -r requirements.lock

ci: lint test integration-test verify-fixtures secret-scan demo report
	@echo "ci: all offline gates passed"

clean:
	rm -rf reports .pytest_cache .mypy_cache .ruff_cache .hypothesis build *.egg-info
	find src tests scripts -name __pycache__ -type d -prune -exec rm -rf {} +

reset: clean
	rm -rf $(VENV)
