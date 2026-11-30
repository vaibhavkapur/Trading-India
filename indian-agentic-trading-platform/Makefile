# Indian Agentic Trading Platform — flagship integration project.
# Fixture mode, synthetic data, loopback only. There is no live execution target.
#
# The 30 sibling components are read from TRADING_INDIA_ROOT (default: the parent directory).

SHELL := /bin/bash
PY ?= python3
export TRADING_INDIA_ROOT ?= $(abspath ..)
export TRADING_MODE ?= fixture
PG_ENV = set -a; [ -f .run/secrets.env ] && . .run/secrets.env; set +a;

.PHONY: help setup contracts up down status demo demo-research demo-faults test integration-test e2e replay-check eval bench security sbom restore-drill ui-e2e report ci reset-fixture web-dev

help:
	@sed -n 's/^## //p' $(MAKEFILE_LIST)

## make setup              build private copies of all 30 components, the flagship binaries and the UI
setup:
	$(PY) scripts/stack.py setup

## make contracts          validate schemas, canonical-hash vectors (Go and Python), the scenario and adapter descriptors
contracts:
	go test -count=1 ./contracts/ ./internal/canon/ ./internal/money/ ./internal/mode/ ./internal/scenario/
	cd orchestrator && PYTHONPATH=. $(PY) -m unittest discover -s tests
	$(PY) scripts/build_scenario.py --check
	go run ./cmd/platformctl registry >/dev/null && echo "adapter descriptors: ok"

## make up                 start PostgreSQL, the component daemons and the flagship services (prints the login code)
up:
	$(PY) scripts/stack.py up

## make down               stop everything; state and evidence are preserved
down:
	$(PY) scripts/stack.py down

status:
	$(PY) scripts/stack.py status

## make demo               end-to-end synthetic cash-equity workflow (needs `make up`)
demo:
	$(PY) scripts/demo.py cash

## make demo-research      portfolio, research, quant and options workbench (needs `make up`)
demo-research:
	$(PY) scripts/demo.py research

## make demo-faults        duplicate submit, matcher outage, restart recovery and kill switch on the real stack (needs `make up`)
demo-faults:
	$(PY) scripts/demo.py faults

## make test               unit, property and invariant tests (coordinator tests need PostgreSQL; skipped tests are reported as skipped)
test:
	@mkdir -p .run
	@$(PG_ENV) docker compose up -d --wait >/dev/null 2>&1 || echo "note: PostgreSQL not started; database tests will be reported as skipped"
	@$(PG_ENV) go test -count=1 -json ./... > .run/go-test.json; rc=$$?; $(PY) scripts/report.py --go-summary; exit $$rc
	cd orchestrator && PYTHONPATH=. $(PY) -m unittest discover -s tests

## make integration-test   every adapter against its real component (contract, common scenario, error path); stack must be down
integration-test:
	$(PY) scripts/integration_test.py

## make e2e                reset fixture state, start the stack, run the API workflow tests, stop
e2e:
	$(PY) scripts/e2e.py

## make replay-check       run the cash demo twice from a reset stack and compare canonical economic results
replay-check:
	$(PY) scripts/replay_check.py

## make eval               agent evals, deterministic baseline (offline)
eval:
	$(PY) scripts/eval_agent.py

## make bench              measured local workload against the running stack (needs `make up`)
bench:
	$(PY) scripts/bench.py

## make security           secret scan, boundary checks, dependency and license inventory
security:
	$(PY) scripts/security_check.py

## make sbom               CycloneDX inventory of the flagship's Go modules and npm packages (reports/sbom.cdx.json)
sbom:
	$(PY) scripts/sbom.py

## make restore-drill      back up, destroy and restore fixture state on the real stack, then verify it (stack must be down)
restore-drill:
	$(PY) scripts/restore_drill.py

## make ui-e2e             browser tests of the workstation on the real stack (uses the installed Chrome; stack must be down)
ui-e2e:
	$(PY) scripts/ui_e2e.py

## make report             component lock, integration matrix and validation summary from recorded evidence
report:
	go run ./cmd/platformctl lock generate
	$(PY) scripts/report.py

## make ci                 full offline fixture verification (after `make setup`; the browser tests need Chrome installed)
ci: contracts test integration-test e2e ui-e2e replay-check restore-drill eval security sbom report
	@echo "ci complete: see reports/validation.md"

## make reset-fixture      wipe FIXTURE state only (asks for confirmation); never touches another mode
reset-fixture:
	@read -p "Wipe fixture database and component run state? Type 'reset fixture' to confirm: " a; [ "$$a" = "reset fixture" ] || { echo aborted; exit 1; }
	$(PY) scripts/stack.py reset --yes-reset-fixture-data

web-dev:
	cd web && npm run dev
