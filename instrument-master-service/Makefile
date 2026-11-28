GO := ./scripts/go.sh
export GO
export GOPROXY := off
export GOWORK := off
export GOCACHE ?= $(CURDIR)/.local/go-cache
BIN := .local/imaster
SOURCES := $(shell find cmd internal -name '*.go')

.PHONY: fixture-check setup lint test integration-test security demo report ci postgres-test seed serve
setup: $(BIN)
$(BIN): $(SOURCES) go.mod .go-version scripts/go.sh
	mkdir -p .local
	$(GO) build -trimpath -o $@ ./cmd/imaster
lint:
	test -z "$$(gofmt -l cmd internal)"
	$(GO) vet ./...
test:
	$(GO) test ./...
integration-test:
	$(GO) test -race -count=1 ./internal/master -run Integration
security:
	python3 scripts/security.py
demo: setup
	python3 scripts/report.py
report: setup
	python3 scripts/report.py --out .local/report.json
fixture-check:
	python3 scripts/generate_fixtures.py --check
ci: fixture-check lint test integration-test security report
postgres-test: setup
	./scripts/postgres-test.sh
seed: setup
	$(BIN) init
	$(BIN) apply fixtures/2026-11-20/manifest.json
	$(BIN) apply fixtures/2026-11-27/manifest.json
serve: setup
	$(BIN) serve
.PHONY: http-test
http-test: setup
	python3 scripts/http_test.py
