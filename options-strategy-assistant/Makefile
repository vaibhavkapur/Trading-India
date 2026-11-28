PYTHON ?= $(or $(shell command -v python3.12),$(firstword $(wildcard $(HOME)/.local/share/uv/python/cpython-3.12-*/bin/python3.12)),python3.12)
VENV ?= .venv
BIN := $(VENV)/bin
WHEELHOUSE ?= .wheelhouse
export PYTHONPATH := $(CURDIR)/src
export PIP_DISABLE_PIP_VERSION_CHECK := 1
.PHONY: setup setup-offline wheels lint format test integration-test security ci demo report serve
setup:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install $(if $(wildcard $(WHEELHOUSE)/*.whl),--no-index --find-links "$(WHEELHOUSE)") -r requirements.lock
wheels:
	$(PYTHON) -m pip download --only-binary=:all: -r requirements.lock -d "$(WHEELHOUSE)"
setup-offline:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --no-index --find-links "$(WHEELHOUSE)" -r requirements.lock
lint:
	$(BIN)/ruff check src tests scripts
	$(BIN)/ruff format --check src tests scripts
format:
	$(BIN)/ruff format src tests scripts
test:
	$(BIN)/python -m unittest discover -s tests -v
integration-test:
	$(BIN)/python -m unittest tests.test_api tests.test_scenarios -v
security:
	$(BIN)/python -m pip check
	$(BIN)/python scripts/audit.py
	$(BIN)/python scripts/secrets.py
ci: lint test report security
demo:
	$(BIN)/python -m strategy_assistant demo
report:
	$(BIN)/python -m strategy_assistant report
serve:
	$(BIN)/uvicorn strategy_assistant.api:app --host 127.0.0.1 --port 8000 --no-access-log
