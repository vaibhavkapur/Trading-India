PYTHON ?= $(shell command -v python3.12 || command -v python3)
PY := .venv/bin/python
WHEELHOUSE ?= .wheelhouse
export PYTHONPATH := src
export PIP_NO_CACHE_DIR := 1
export PIP_DISABLE_PIP_VERSION_CHECK := 1

.PHONY: setup wheels lint test integration-test security demo report check serve
wheels:
	$(PYTHON) -m pip download --only-binary=:all: -r requirements.lock -d "$(WHEELHOUSE)"

setup:
	@test -x $(PY) || ($(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else "Set PYTHON to a Python 3.12 interpreter")' && $(PYTHON) -m venv .venv)
	$(PY) -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else "Set PYTHON to Python 3.12 and recreate .venv")'
	$(PY) -m pip install $(if $(wildcard $(WHEELHOUSE)/*.whl),--no-index --find-links "$(WHEELHOUSE)") -r requirements.lock

lint:
	.venv/bin/ruff format --check src tests scripts
	.venv/bin/ruff check src tests scripts

test:
	$(PY) -m unittest discover -s tests/unit -v
	$(PY) -m unittest discover -s tests/contract -v

integration-test:
	$(PY) -m unittest discover -s tests/integration -v
	$(PY) -m unittest discover -s tests/scenarios -v

security:
	$(PY) -m pip check
	$(PY) scripts/audit.py
	$(PY) scripts/check_secrets.py

demo:
	$(PY) -m fo_margin demo

report:
	$(PY) -m fo_margin report --output reports/demo.json
	$(PY) scripts/validate.py

check: lint test integration-test security report

serve:
	$(PY) -m uvicorn fo_margin.api:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --limit-concurrency 16 --no-access-log --log-config docs/logging.json
