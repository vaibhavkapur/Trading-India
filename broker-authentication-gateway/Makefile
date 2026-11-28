# Broker authentication gateway. Every target except setup-postgres and
# integration-test-postgres runs offline against synthetic fixtures.

SHELL       := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

GO      ?= go
BIN     := bin/authgateway
# No module or toolchain downloads: the core module has no dependencies.
OFFLINE := GOPROXY=off GOTOOLCHAIN=local

.PHONY: help setup build lint test integration-test demo demo-http example bench report ci \
        generate clean setup-postgres integration-test-postgres build-postgres

help: ## List the targets.
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  %-28s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Check the toolchain and build. Offline; nothing is downloaded.
	@$(GO) version
	@$(OFFLINE) $(GO) mod verify
	@$(OFFLINE) $(GO) build ./...
	@for t in staticcheck golangci-lint govulncheck gitleaks; do \
	  command -v $$t >/dev/null 2>&1 && echo "optional tool $$t: found" || echo "optional tool $$t: not installed (make lint will report it as skipped)"; \
	done
	@echo "setup complete. Default mode is fixture (offline, synthetic). Try: make demo"

build: ## Build bin/authgateway (dependency-free; file store only).
	@mkdir -p bin
	$(OFFLINE) $(GO) build -trimpath -o $(BIN) ./cmd/authgateway

lint: ## gofmt, go vet, dependency checks, secret scan; optional tools if installed.
	@bash scripts/lint.sh

test: ## All unit, contract, integration and scenario tests, with the race detector.
	$(OFFLINE) $(GO) test -race -count=1 ./...

integration-test: ## Cross-component suites only: required scenarios, HTTP API, CLI, demo, example.
	$(OFFLINE) $(GO) test -race -count=1 -v ./gateway/ ./internal/httpapi/ ./internal/cli/ ./internal/demo/ ./examples/... \
	  | grep -E '^(--- (PASS|FAIL|SKIP)|    --- FAIL|FAIL|ok|panic)' 

demo: ## Offline end-to-end demo, including the failure scenarios.
	@$(OFFLINE) $(GO) run ./cmd/authgateway demo

demo-http: ## The same flow over a real loopback listener, driven with curl.
	@$(OFFLINE) bash examples/http-walkthrough.sh

example: ## A consumer adapter using a scoped handle.
	@$(OFFLINE) $(GO) run ./examples/adapter

bench: ## Benchmarks (see reports/validation-report.md for how to read them).
	$(OFFLINE) $(GO) test -run '^$$' -bench . -benchmem -benchtime 200x ./gateway/ ./internal/vault/

report: ## Run tests, benchmarks and lint, and write reports/validation-report.{json,md}.
	@bash scripts/report.sh

ci: lint test demo demo-http report ## Everything the offline CI runs.

generate: ## Regenerate docs/broker-matrix.md and .env.example from the code.
	$(OFFLINE) $(GO) run ./cmd/authgateway brokers --markdown > docs/broker-matrix.md
	$(OFFLINE) $(GO) run ./cmd/authgateway env --example > .env.example

clean: ## Remove build output and raw report files. Leaves .authgw/ (your local data) alone.
	rm -rf bin reports/raw

# --- Optional PostgreSQL store. Needs network access the first time. ---------

setup-postgres: ## Download the postgres module's dependencies (pgx; test-only embedded PostgreSQL).
	cd postgres && $(GO) mod download

build-postgres: ## Build bin/authgateway-pg, the binary with the PostgreSQL driver.
	@mkdir -p bin
	cd postgres && $(GO) build -trimpath -o ../bin/authgateway-pg ./cmd/authgateway-pg

integration-test-postgres: ## Opt-in: store and gateway tests against a real local PostgreSQL 16.
	@bash scripts/postgres-test.sh -v
