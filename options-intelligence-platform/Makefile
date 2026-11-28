PYTHON ?= python3
RUFF ?= $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
PORT ?= 8765
export PYTHONPATH := src:.
export PYTHONDONTWRITEBYTECODE := 1
.PHONY: setup setup-tools lint format security test integration-test demo report serve ci
setup:
	@$(PYTHON) -c 'import sys; assert sys.version_info >= (3,9), "Python 3.9+ required"'
	@$(PYTHON) -c 'from options_intel.domain import load_bundle; load_bundle(); print("Fixture ready")'

setup-tools:
	$(PYTHON) -m venv .venv
	.venv/bin/python -m pip install -r requirements-dev.txt

lint:
	@$(PYTHON) -c 'import subprocess,sys; assert subprocess.check_output([sys.argv[1], "--version"], text=True).strip() == "ruff 0.17.6", "install the pinned Ruff version with make setup-tools"' "$(RUFF)"
	$(RUFF) check src scripts tests
	$(RUFF) format --check src scripts tests

format:
	$(RUFF) format src scripts tests

security:
	$(PYTHON) scripts/security.py

test:
	$(PYTHON) -m unittest -v tests.test_contract tests.test_model tests.test_scenarios

integration-test:
	$(PYTHON) -m unittest -v tests.test_integration

demo:
	$(PYTHON) -m options_intel demo

report:
	$(PYTHON) -m options_intel report

serve:
	$(PYTHON) -m options_intel serve --port $(PORT)

ci: setup lint test integration-test demo report security

