SHELL := /bin/sh
export GOPROXY := off
export GOSUMDB := off
export GOTOOLCHAIN := local
export GOWORK := off
export GOTELEMETRY := off
export GOCACHE ?= $(CURDIR)/build/gocache

BIN := build/trading-terminal
GOFILES := $(shell find cmd internal fixtures web tests -type f)

.PHONY: setup lint test integration-test security demo report serve reset ci clean

setup: $(BIN)

$(BIN): $(GOFILES) go.mod
	@mkdir -p build
	go build -trimpath -o $(BIN) ./cmd/terminal

lint:
	@test -z "$$(gofmt -l cmd internal fixtures web tests)" || { gofmt -l cmd internal fixtures web tests; exit 1; }
	go vet ./...
	node --check web/static/terminal.js

test:
	go test -count=1 ./tests/unit ./tests/contract
	node tests/unit/ui_a11y_test.mjs

integration-test:
	go test -race -count=1 ./tests/integration ./tests/scenarios

security:
	python3 scripts/audit.py go

demo: setup
	@$(BIN) demo

report: setup
	@mkdir -p build
	@$(BIN) report build/report.json
	@echo 'Validation report written to build/report.json'

serve: setup
	@$(BIN) serve

reset: setup
	@$(BIN) reset

ci: setup lint security test integration-test demo report

clean:
	rm -rf build out reports
