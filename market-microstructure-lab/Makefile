PYTHON ?= python3
RUFF ?= $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
OUT ?= build
FIXTURE = fixtures/hand-book.v1.json
LAB = $(PYTHON) -m microstructure
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: setup lint format security test integration-test demo experiment benchmark report ci

setup:
	@$(PYTHON) -c 'import sys; assert sys.version_info >= (3, 9), "Python 3.9+ required"; import microstructure.analysis'

lint:
	@$(PYTHON) scripts/check_tool.py "$(RUFF)"
	$(RUFF) check --no-cache .
	$(RUFF) format --no-cache --check .

format:
	$(RUFF) format --no-cache .

security:
	$(PYTHON) scripts/offline_scan.py

test:
	$(PYTHON) -m unittest -v tests.test_analysis

integration-test:
	$(PYTHON) -m unittest -v tests.test_cli

demo:
	@$(LAB) analyze $(FIXTURE)

experiment:
	$(LAB) experiment --seed 25 --count 5000 --stride 5 --output "$(OUT)/sampling.json"

benchmark:
	$(LAB) benchmark --seed 25 --count 5000 --runs 3 --output "$(OUT)/benchmark.json"

report: experiment benchmark
	$(LAB) analyze $(FIXTURE) --output "$(OUT)/analysis.json"

ci: setup lint security test integration-test report
