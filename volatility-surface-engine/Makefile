# Indian Volatility Surface Engine
# Every target except `setup` and `lock` runs completely offline on synthetic fixtures.

VENV   ?= .venv
PY     := $(VENV)/bin/python
PYTHON ?= python3
CODE   := src tests scripts

export PYTHONPATH := src

.DEFAULT_GOAL := help
.PHONY: help setup lock lint format test integration-test demo report serve \
        fixtures examples ci clean

help:
	@echo "setup             create $(VENV) and install pinned dependencies"
	@echo "lock              regenerate requirements.lock from $(VENV)"
	@echo "lint              ruff check/format, mypy, bandit, and secret scan"
	@echo "format            apply ruff formatting and safe fixes"
	@echo "test              run unit and contract tests"
	@echo "integration-test  run integration and required-scenario tests"
	@echo "demo              run offline synthetic NSE:NIFTY demo (clean, arbitrage, sparse)"
	@echo "report            export machine-readable validation report, assumptions, and Plotly bundles"
	@echo "serve             run the read-only FastAPI server on 127.0.0.1:8023"
	@echo "fixtures          regenerate synthetic NSE:NIFTY fixtures"
	@echo "examples          refresh example output bundles in examples/"
	@echo "ci                lint + test + integration-test + demo + report"

setup:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements.lock
	$(PY) -m pip install --no-deps --no-build-isolation .

lock:
	$(PY) -m pip freeze --exclude-editable | sort -f > requirements.lock.new
	@echo "Review requirements.lock.new and replace requirements.lock."

lint:
	$(PY) -m ruff check $(CODE)
	$(PY) -m ruff format --check $(CODE)
	$(PY) -m mypy src scripts
	$(PY) -m bandit -q -c pyproject.toml -r src scripts
	$(PY) scripts/secret_scan.py

format:
	$(PY) -m ruff format $(CODE)
	$(PY) -m ruff check --fix $(CODE)

test:
	$(PY) -m pytest tests/unit tests/contract

integration-test:
	$(PY) -m pytest tests/integration tests/scenarios

demo:
	@TRADING_MODE=fixture VSE_LOG_LEVEL=WARNING $(PY) -m india_vol_surface demo --out reports/demo

report:
	@TRADING_MODE=fixture VSE_LOG_LEVEL=WARNING $(PY) scripts/validation_report.py --out reports --fixtures fixtures/v1

serve:
	TRADING_MODE=fixture $(PY) -m india_vol_surface serve

fixtures:
	$(PY) scripts/generate_fixtures.py

examples:
	@TRADING_MODE=fixture VSE_LOG_LEVEL=WARNING $(PY) -m india_vol_surface build --scenario clean --out examples > /dev/null
	@TRADING_MODE=fixture VSE_LOG_LEVEL=WARNING $(PY) -m india_vol_surface build --scenario arbitrage --out examples > /dev/null

ci: lint test integration-test demo report

clean:
	rm -rf reports .pytest_cache .ruff_cache .mypy_cache build dist
	find . -name __pycache__ -type d -not -path "./$(VENV)/*" -prune -exec rm -rf {} +
