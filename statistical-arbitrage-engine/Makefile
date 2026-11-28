PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
PYTEST := $(if $(wildcard .venv/bin/pytest),.venv/bin/pytest,pytest)
RUFF := $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
MYPY := $(if $(wildcard .venv/bin/mypy),.venv/bin/mypy,mypy)

export PYTHONPATH := src
export PYTHONDONTWRITEBYTECODE := 1
export TRADING_MODE ?= fixture

REPORT_PATH ?= reports/robustness_report.json
FIXTURE_DIR ?= fixtures/synthetic_v1

.PHONY: setup lint security test integration-test demo report health benchmark clean check ci

setup:
	@if [ ! -d .venv ]; then python3 -m venv .venv; fi
	@$(PYTHON) -c "import numpy, statsmodels, polars, duckdb" 2>/dev/null || $(PYTHON) -m pip install -e ".[dev]"
	@$(PYTHON) -m stat_arb generate-fixtures --output-dir "$(FIXTURE_DIR)" --seed 20261128

lint:
	$(RUFF) check src tests examples scripts
	$(RUFF) format --check src tests examples scripts
	$(MYPY) src/stat_arb

security:
	$(PYTHON) scripts/offline_scan.py

test:
	$(PYTEST) tests/unit tests/contract

integration-test:
	$(PYTEST) tests/integration tests/scenarios

demo:
	$(PYTHON) examples/run_demo.py --fixture-dir "$(FIXTURE_DIR)"

report:
	$(PYTHON) -m stat_arb report --fixture-dir "$(FIXTURE_DIR)" --output "$(REPORT_PATH)"

health:
	$(PYTHON) -m stat_arb health --fixture-dir "$(FIXTURE_DIR)"

benchmark:
	$(PYTHON) scripts/benchmark.py --fixture-dir "$(FIXTURE_DIR)"

clean:
	rm -rf reports build .pytest_cache .ruff_cache .mypy_cache

check: lint security test integration-test
ci: setup check demo report
