SHELL := /bin/sh
export GOPROXY := off
export GOSUMDB := off
export GOTOOLCHAIN := local
export GOFLAGS := -mod=vendor
export GOCACHE ?= $(CURDIR)/build/gocache
BIN := build/oms
GOFILES := $(shell find cmd internal fixtures web -type f)
.PHONY: setup lint test integration-test postgres-test security ci demo report serve serve-demo verify rebuild
setup: $(BIN)
$(BIN): $(GOFILES) go.sum go.mod vendor/modules.txt
	@mkdir -p build
	go build -trimpath -o $(BIN) ./cmd/oms
lint:
	@test -z "`gofmt -l cmd internal fixtures web`" || { gofmt -l cmd internal fixtures web; exit 1; }
	go vet ./...
	node --check web/blotter.js
test:
	go test ./...
integration-test:
	go test -race -count=1 ./internal/oms
postgres-test:
	@test -n "$$OMS_TEST_POSTGRES_URL" || { echo 'Set OMS_TEST_POSTGRES_URL to a disposable PostgreSQL database.'; exit 1; }
	go test -race -count=1 ./internal/oms -run Postgres
security:
	python3 scripts/audit.py
ci: setup lint test integration-test security report
demo: setup
	@$(BIN) demo
report: setup
	@$(BIN) report > build/report.tmp && mv build/report.tmp build/report.json
	@echo 'Validation report written to build/report.json'
serve serve-demo verify rebuild: setup
	@$(BIN) $@
.PHONY: benchmark
benchmark: setup
	@python3 scripts/benchmark.py > build/benchmark.tmp && mv build/benchmark.tmp build/benchmark.json
	@echo 'Timing samples written to build/benchmark.json'
