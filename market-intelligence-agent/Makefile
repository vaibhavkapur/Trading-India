PYTHON ?= python3
RUFF ?= $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
export PYTHONPATH := $(CURDIR)/src
CLI = $(PYTHON) -m market_intelligence
AS_OF ?= 2026-11-26T17:00:00+05:30

.PHONY: setup setup-dev lint format security test integration-test demo report status ci

setup:
	$(PYTHON) -c "import sqlite3, sys; from zoneinfo import ZoneInfo; assert sys.version_info >= (3,9); ZoneInfo('Asia/Kolkata')"
	$(PYTHON) -c "from market_intelligence.fixtures import Registry; from pathlib import Path; Registry.load(Path('config/sources.v1.json'), 'fixture')"

setup-dev: setup
	$(PYTHON) -m venv .venv
	.venv/bin/python -m pip install --disable-pip-version-check -r requirements-dev.lock

lint:
	$(RUFF) check src scripts tests
	$(RUFF) format --check src scripts tests

format:
	$(RUFF) format src scripts tests

security:
	$(PYTHON) scripts/security.py

test:
	$(PYTHON) -m unittest -v tests.test_domain tests.test_scenarios

integration-test:
	$(PYTHON) -m unittest -v tests.test_integration

demo:
	$(CLI) brief --as-of "$(AS_OF)" --format text

report:
	$(PYTHON) scripts/report.py build/validation.json

status:
	$(CLI) status

ci: setup lint security test integration-test demo report
