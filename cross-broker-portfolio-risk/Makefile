# Cross-Broker Portfolio Risk Engine
# Every target except `setup`, `lock` and `audit` runs offline on synthetic fixtures.

VENV   ?= .venv
AUDIT_VENV ?= .venv-audit
PY     := $(VENV)/bin/python
PYTHON ?= python3
CODE   := src tests scripts

.DEFAULT_GOAL := help
.PHONY: help setup lock lint format test integration-test demo report serve \
        fixtures examples benchmark audit ci clean

help:
	@echo "setup             create $(VENV) and install pinned dependencies (needs network once)"
	@echo "lint              ruff, format check, mypy, bandit and the secret scan"
	@echo "format            apply ruff formatting and safe fixes"
	@echo "test              unit and contract tests"
	@echo "integration-test  integration and scenario tests"
	@echo "demo              walk through the baseline and the degraded (failure) scenario"
	@echo "report            write risk reports, assumptions and the validation report to reports/"
	@echo "serve             run the read-only API on 127.0.0.1:8029"
	@echo "fixtures          regenerate synthetic fixtures from scripts/generate_fixtures.py"
	@echo "examples          refresh the example reports in examples/"
	@echo "benchmark         print timing observations"
	@echo "audit             pip-audit against a vulnerability database (needs network)"
	@echo "ci                lint + test + integration-test + report"

setup:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements.lock
	$(PY) -m pip install --no-deps -e .

lock:
	$(PY) -m pip freeze --exclude-editable | sort -f > requirements.lock.new
	@echo "Review requirements.lock.new, keep the header comments, then replace requirements.lock."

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
	@TRADING_MODE=fixture CBPR_LOG_LEVEL=WARNING $(PY) -m cross_broker_risk demo

report:
	@TRADING_MODE=fixture $(PY) scripts/validation_report.py --out reports

serve:
	TRADING_MODE=fixture $(PY) -m cross_broker_risk serve

fixtures:
	$(PY) scripts/generate_fixtures.py

examples:
	@TRADING_MODE=fixture CBPR_LOG_LEVEL=WARNING $(PY) -m cross_broker_risk report --scenario baseline --out examples
	@TRADING_MODE=fixture CBPR_LOG_LEVEL=WARNING $(PY) -m cross_broker_risk report --scenario degraded --out examples

benchmark:
	@$(PY) scripts/benchmark.py

# pip-audit lives in its own environment so that auditing never changes the
# pinned environment being audited.
audit:
	$(PYTHON) -m venv $(AUDIT_VENV)
	$(AUDIT_VENV)/bin/python -m pip install --quiet "pip-audit>=2.7,<3"
	$(AUDIT_VENV)/bin/pip-audit --cache-dir $(AUDIT_VENV)/cache \
		--path $$($(PY) -c "import sysconfig; print(sysconfig.get_paths()['purelib'])")

ci: lint test integration-test report

clean:
	rm -rf reports $(AUDIT_VENV) .pytest_cache .ruff_cache .mypy_cache build dist
	find src tests scripts -name __pycache__ -type d -prune -exec rm -rf {} +
