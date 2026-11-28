# Indian equity backtesting platform. Everything here is offline and synthetic except
# `setup` (downloads the pinned packages) and `audit` (asks PyPI about known advisories).
#
#   make setup && make ci && make demo && make report
#
# Use another environment directory with `make VENV=path ...`.

VENV    ?= .venv
PYTHON  ?= python3
BIN     := $(VENV)/bin
PY      := PYTHONPATH=src $(BIN)/python
CLI     := $(PY) -m equity_backtest
DATA    ?= data/synthetic
RUNS    ?= runs
REPORTS ?= reports
CONFIG  ?= configs/demo.json
# PYSEC-2026-1845 (pytest's predictable /tmp directory) is fixed only in pytest 9.0.3,
# which needs Python 3.10. Tests here use a project-local --basetemp instead; see
# docs/assumptions.md. Remove this once the lock file can move to pytest >= 9.0.3.
AUDIT_IGNORE ?= PYSEC-2026-1845
AUDIT_VENV   ?= $(VENV)-audit

.DEFAULT_GOAL := help
.PHONY: help setup deps-check lint format test integration-test fixtures demo failure-demo \
        example report bench mutation-check secret-scan audit ci clean

help:
	@echo "setup             create $(VENV) and install the pinned dependencies"
	@echo "lint              ruff check, ruff format --check, dependency check, secret scan"
	@echo "format            rewrite files with ruff format and apply safe lint fixes"
	@echo "test              unit, contract and scenario tests"
	@echo "integration-test  end-to-end tests: CLI, golden fixture, DuckDB, walk-forward"
	@echo "demo              generate fixtures, run a backtest, verify it, walk forward"
	@echo "failure-demo      break inputs on purpose and show each one refused"
	@echo "report            write $(REPORTS)/report.json and report.md with the evidence"
	@echo "example           run a strategy written against the Python API"
	@echo "bench             time the simulator on larger synthetic universes"
	@echo "mutation-check    break the simulator on purpose and check the tests notice"
	@echo "audit             ask PyPI for advisories on the pinned packages (needs network)"
	@echo "ci                lint, test, integration-test"
	@echo "clean             remove generated data, runs, reports and caches"

$(BIN)/python:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --quiet --disable-pip-version-check -r requirements.lock

setup: $(BIN)/python
	@$(PY) -c "import equity_backtest, polars, duckdb; print('ready: equity_backtest', equity_backtest.__version__, '| polars', polars.__version__, '| duckdb', duckdb.__version__)"

# The environment must be self-consistent and must be exactly the lock file.
deps-check: $(BIN)/python
	$(BIN)/python -m pip check
	$(PY) scripts/check_lock.py requirements.lock

secret-scan: $(BIN)/python
	$(PY) scripts/secret_scan.py

lint: $(BIN)/python
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	@$(MAKE) --no-print-directory deps-check secret-scan

format: $(BIN)/python
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

test: $(BIN)/python
	$(BIN)/python -m pytest tests/unit tests/contract tests/scenarios

integration-test: $(BIN)/python
	$(BIN)/python -m pytest tests/integration

fixtures: $(BIN)/python
	$(CLI) gen-fixtures --out $(DATA) > /dev/null

# The run directory of the last `run`, read from its job status file.
LAST_RUN = $$($(PY) -c "import json; print(json.load(open('$(RUNS)/status/run.json'))['summary']['run_dir'])")

demo: fixtures
	@echo "== 1/5 validate the synthetic dataset =="
	$(CLI) validate $(DATA) > /dev/null
	@echo "== 2/5 run the backtest =="
	$(CLI) run --config $(CONFIG) --dataset $(DATA) --out $(RUNS)
	@echo "== 3/5 re-run it from its manifest and compare hashes =="
	$(CLI) verify $(LAST_RUN) > /dev/null
	@echo "== 4/5 walk-forward evaluation =="
	$(CLI) walk-forward --config $(CONFIG) --dataset $(DATA) --out $(RUNS) > /dev/null
	@echo "== 5/5 the report =="
	@$(CLI) show $(LAST_RUN)
	@echo
	@echo "Verified. The run directory, walk-forward report and job status are under $(RUNS)/."

failure-demo: $(BIN)/python
	$(PY) examples/failure_demo.py

example: $(BIN)/python
	$(PY) examples/custom_strategy.py

report: fixtures
	$(PY) scripts/make_report.py --config $(CONFIG) --out $(REPORTS)

bench: $(BIN)/python
	$(PY) scripts/benchmark.py --out $(REPORTS)

# Break the simulator on purpose, one behaviour at a time, and check a test notices.
mutation-check: $(BIN)/python
	$(PY) scripts/mutation_check.py --out $(REPORTS)/mutation.json > /dev/null

# pip-audit lives in its own environment so that the project's stays equal to the lock.
audit:
	test -x $(AUDIT_VENV)/bin/pip-audit || \
		($(PYTHON) -m venv $(AUDIT_VENV) && $(AUDIT_VENV)/bin/python -m pip install --quiet pip-audit)
	$(AUDIT_VENV)/bin/pip-audit -r requirements.lock --no-deps --disable-pip \
		--cache-dir $(AUDIT_VENV)/cache $(addprefix --ignore-vuln ,$(AUDIT_IGNORE))

ci: lint test integration-test

clean:
	rm -rf data runs reports .pytest_cache .pytest_tmp .ruff_cache
	$(PYTHON) -c "import pathlib, shutil; [shutil.rmtree(p, ignore_errors=True) for d in ('src', 'tests', 'scripts', 'examples') for p in pathlib.Path(d).rglob('__pycache__')]"
