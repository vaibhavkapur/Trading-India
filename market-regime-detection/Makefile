PYTHON ?= python3
RUFF ?= $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
REPORT ?= build/regime-report.json
export PYTHONPATH := src
export PYTHONDONTWRITEBYTECODE := 1
export TRADING_MODE ?= fixture

.PHONY: setup setup-tools lint security test integration-test demo report check ci

setup:
	@$(PYTHON) -c "import sys; assert sys.version_info >= (3,9), 'Python 3.9+ required'"
	@$(PYTHON) -m india_regime run --as-of 2024-01-01T10:05:00Z > /dev/null

setup-tools:
	$(PYTHON) -m venv .venv
	.venv/bin/python -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements-tools.lock

lint:
	@$(RUFF) --version | $(PYTHON) -c "import sys; assert sys.stdin.read().strip() == 'ruff 0.17.6', 'use make setup-tools or set RUFF'"
	$(RUFF) check src scripts tests
	$(RUFF) format --check src scripts tests

security:
	$(PYTHON) scripts/offline_scan.py

test:
	$(PYTHON) -m unittest -v tests.test_contracts tests.test_features_model

integration-test:
	$(PYTHON) -m unittest -v tests.test_scenarios tests.test_cli

demo:
	$(PYTHON) -m india_regime demo

report:
	$(PYTHON) -m india_regime run --output "$(REPORT)"

check: setup lint security test integration-test
ci: check demo report
