# Indian Trading Tax & Cost Engine
# All verification, demo, and report targets run completely offline on synthetic fixtures.

VENV   ?= .venv
PY     := $(VENV)/bin/python
PYTHON ?= python3
CODE   := src tests scripts

.DEFAULT_GOAL := help
.PHONY: help setup lint format security test integration-test demo report serve ci clean

help:
	@echo "setup             create $(VENV) and install pinned dependencies"
	@echo "lint              ruff check, format check, security and secret scans"
	@echo "format            apply ruff formatting and safe fixes"
	@echo "security          run offline static security scan and secret/PII scan"
	@echo "test              run unit and contract tests"
	@echo "integration-test  run integration and scenario tests"
	@echo "demo              run baseline + failure-mode demo on synthetic fixtures"
	@echo "report            generate machine-readable validation, FY, and benchmark reports"
	@echo "serve             run local FastAPI service on 127.0.0.1:8030"
	@echo "ci                lint + test + integration-test + report"
	@echo "clean             remove generated caches and local reports"

setup:
	$(PYTHON) -m uv venv --python 3.12 $(VENV)
	$(PYTHON) -m uv pip install --offline --python $(PY) -r requirements.lock
	$(PYTHON) -m uv pip install --offline --no-build-isolation --no-deps --python $(PY) -e .

lint:
	$(PY) -m ruff check $(CODE)
	$(PY) -m ruff format --check $(CODE)
	$(PY) scripts/security_scan.py
	$(PY) scripts/secret_scan.py

format:
	$(PY) -m ruff format $(CODE)
	$(PY) -m ruff check --fix $(CODE)

security:
	$(PY) scripts/security_scan.py
	$(PY) scripts/secret_scan.py

test:
	TRADING_MODE=fixture $(PY) -m pytest tests/unit tests/contract

integration-test:
	TRADING_MODE=fixture $(PY) -m pytest tests/integration tests/scenarios

demo:
	TRADING_MODE=fixture TTCE_LOG_LEVEL=WARNING $(PY) -m tax_cost_engine.services.cli demo

report:
	TRADING_MODE=fixture TTCE_LOG_LEVEL=WARNING $(PY) scripts/validation_report.py --out reports

serve:
	TRADING_MODE=fixture $(PY) -m tax_cost_engine.services.cli serve

ci: lint test integration-test report

clean:
	rm -rf reports .local .pytest_cache .ruff_cache build dist
	find . -name __pycache__ -type d -not -path "./$(VENV)/*" -prune -exec rm -rf {} +
