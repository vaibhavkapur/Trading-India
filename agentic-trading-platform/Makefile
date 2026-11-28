# Agentic Trading Platform India - developer entry points.
#
# Everything here runs offline against synthetic fixtures, except `setup`
# (downloads dependencies) and `security` (queries vulnerability databases).
# No target can place a real order: the only execution mode is `fixture`.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

PY        := .venv/bin/python
GATE_BIN  := bin/policy-gate
REPORTS   := reports
GO_PKGS   := ./...

# Use the uv on PATH if there is one. Otherwise `make setup` installs uv into
# .tooling/ inside this project, and keeps its interpreter and cache there
# too, so nothing is installed globally.
UV := $(shell command -v uv 2>/dev/null)
ifeq ($(UV),)
UV := .tooling/uv/bin/uv
export UV_PYTHON_INSTALL_DIR := $(CURDIR)/.tooling/python
export UV_CACHE_DIR := $(CURDIR)/.tooling/uv-cache
endif

export TRADING_MODE ?= fixture

# Import the package from src/ directly. `uv sync` also installs it in editable
# mode, but that relies on a .pth file inside .venv, and Python 3.12+ ignores a
# .pth file that macOS has flagged as hidden (which it can do to files under a
# dot-directory). Setting the path here makes every target independent of that.
export PYTHONPATH := $(CURDIR)/src

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-18s %s\n", $$1, $$2}'

# --- setup ---------------------------------------------------------------------

.PHONY: setup
setup: setup-python build setup-web ## Install pinned dependencies and build the gate (needs network once)

.tooling/uv/bin/uv:
	python3 -m pip install --quiet --disable-pip-version-check --target .tooling/uv uv

.PHONY: setup-python
setup-python: $(UV)
	$(UV) sync --locked

.PHONY: setup-web
setup-web:
	cd web && npm ci --no-audit --no-fund

.PHONY: lock
lock: $(UV) ## Re-resolve Python dependencies and rewrite uv.lock
	$(UV) lock

.PHONY: build
build: ## Compile the Go policy gate into bin/
	cd gate && go build -trimpath -o ../$(GATE_BIN) ./cmd/policy-gate

# --- quality -------------------------------------------------------------------

.PHONY: fmt
fmt: ## Format Go and Python sources
	cd gate && gofmt -w .
	$(PY) -m ruff format src tests scripts examples
	$(PY) -m ruff check --fix-only src tests scripts examples

.PHONY: lint
lint: lint-go lint-python lint-web secrets ## Format check, static analysis and secret scan (offline)

.PHONY: lint-go
lint-go:
	@cd gate && unformatted="$$(gofmt -l .)"; if [ -n "$$unformatted" ]; then echo "gofmt needed:"; echo "$$unformatted"; exit 1; fi
	cd gate && go vet $(GO_PKGS)
	cd gate && go mod verify

.PHONY: lint-python
lint-python:
	$(PY) -m ruff format --check src tests scripts examples
	$(PY) -m ruff check src tests scripts examples
	$(PY) -m mypy

.PHONY: lint-web
lint-web:
	cd web && npm run --silent typecheck

.PHONY: secrets
secrets: ## Scan the tree for credentials (offline)
	$(PY) scripts/secret_scan.py --json $(REPORTS)/secret-scan.json

.PHONY: security
security: ## Dependency vulnerability audit (needs network; not part of offline CI)
	$(PY) -m pip_audit --strict --progress-spinner off --disable-pip --requirement <($(UV) export --locked --no-emit-project --format requirements-txt --quiet)
	cd gate && go run golang.org/x/vuln/cmd/govulncheck@latest $(GO_PKGS)
	cd web && npm audit --audit-level=high

# --- tests ---------------------------------------------------------------------

.PHONY: test
test: test-go test-python test-web ## Unit and contract tests (no processes started)

.PHONY: test-go
test-go:
	cd gate && go test -race -count=1 $(GO_PKGS)

.PHONY: test-python
test-python:
	$(PY) -m pytest tests/unit tests/contract

.PHONY: test-web
test-web:
	cd web && npm test --silent

.PHONY: integration-test
integration-test: build ## Integration and scenario tests against a real gate process on loopback
	$(PY) -m pytest tests/integration tests/scenarios

.PHONY: eval
eval: build ## Prompt-injection, stale-data and approval-replay evaluation suite
	$(PY) -m atp_india.evals --output $(REPORTS)/eval-report.json

.PHONY: mutation
mutation: ## Remove each safety control in turn and check that the tests notice (slow)
	python3 scripts/mutation_check.py --json $(REPORTS)/mutation-report.json

.PHONY: bench
bench: build ## Measure policy evaluation and end-to-end latency on the documented workload
	$(PY) -m atp_india.perf --output $(REPORTS)/perf-report.json

# --- run -----------------------------------------------------------------------

.PHONY: demo
demo: build ## Walk through the six required scenarios against a throwaway gate
	$(PY) -m atp_india.demo --output $(REPORTS)/demo-transcript.json

.PHONY: run-gate
run-gate: build ## Run the policy gate on 127.0.0.1:8080 (fixture mode, data in data/gate)
	$(GATE_BIN)

.PHONY: run-agent
run-agent: ## Run the agent API on 127.0.0.1:8000 (expects the gate to be running)
	$(PY) -m atp_india.api

.PHONY: run-web
run-web: ## Run the approval console on 127.0.0.1:5173 (expects gate and agent)
	cd web && npm run dev

# --- evidence ------------------------------------------------------------------

.PHONY: report
report: build ## Run every offline check and export reports/validation-report.{json,md}
	$(PY) -m atp_india.report --output-dir $(REPORTS)

.PHONY: ci
ci: lint test integration-test eval ## Everything offline CI runs

.PHONY: clean
clean: ## Remove build output and local state (keeps .venv, .tooling and node_modules)
	rm -rf bin data .pytest_cache .ruff_cache .mypy_cache web/dist
	find . -name __pycache__ -type d -not -path './.venv/*' -not -path './.tooling/*' -not -path './web/node_modules/*' -prune -exec rm -rf {} +
