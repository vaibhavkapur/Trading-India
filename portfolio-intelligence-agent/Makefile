UV ?= python3 -m uv
PY := .venv/bin/python
RUFF := .venv/bin/ruff
PYTEST := .venv/bin/pytest
export PYTHONPATH := src
export TRADING_MODE ?= fixture

.PHONY: setup lint format test integration-test security demo report evaluate check serve clean

setup:
	@test -x $(PY) || $(UV) venv --python 3.12 .venv
	$(UV) pip install --offline --python $(PY) -e ".[dev]" || $(UV) pip install --python $(PY) -e ".[dev]"

lint:
	$(RUFF) format --check src tests scripts
	$(RUFF) check src tests scripts

format:
	$(RUFF) format src tests scripts
	$(RUFF) check --fix src tests scripts

test:
	$(PYTEST) tests/unit tests/contract -v

integration-test:
	$(PYTEST) tests/integration tests/scenarios -v

security:
	$(PY) scripts/audit.py
	$(PY) scripts/check_secrets.py

demo:
	$(PY) -m portfolio_intel demo --scenario baseline

report:
	$(PY) scripts/generate_report.py --output reports/validation_report.json --markdown reports/validation_report.md

evaluate:
	$(PY) scripts/evaluate.py --output reports/evaluation_report.json

check: lint test integration-test security report evaluate

serve:
	$(PY) -m uvicorn portfolio_intel.services.api:create_app --factory --host 127.0.0.1 --port 8011

clean:
	rm -rf reports .pytest_cache .ruff_cache
