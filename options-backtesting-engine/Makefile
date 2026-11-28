PYTHON ?= python3
VENV ?= .venv
PY := $(VENV)/bin/python
RUFF := $(VENV)/bin/ruff
export PYTHONPATH := src

.PHONY: setup lint format test integration-test demo report audit ci fixtures

setup:
	$(PYTHON) -m venv "$(VENV)"
	$(PY) -m pip install --disable-pip-version-check --only-binary=:all: --require-hashes $(if $(WHEELHOUSE),--no-index --find-links="$(WHEELHOUSE)") -r requirements.lock

lint:
	$(RUFF) check src scripts tests
	$(RUFF) format --check src scripts tests

format:
	$(RUFF) format src scripts tests

test:
	$(PY) -m unittest discover -s tests -v

integration-test:
	$(PY) -m unittest discover -s tests -p 'test_integration.py' -v

audit:
	$(PY) scripts/audit.py

fixtures:
	$(PY) scripts/generate.py

report:
	$(PY) -m options_backtest

demo: report
	$(PY) scripts/demo.py

ci: lint audit test demo
