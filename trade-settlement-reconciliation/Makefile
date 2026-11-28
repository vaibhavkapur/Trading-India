GO ?= go
export GOPROXY := off
export GOWORK := off
export GOCACHE ?= $(CURDIR)/.local/go-cache

BIN := .local/recon
SOURCES := $(shell find cmd internal -name '*.go')

.PHONY: setup lint test integration-test security demo report serve clean ci

setup: $(BIN)

$(BIN): $(SOURCES) go.mod
	mkdir -p .local
	$(GO) build -trimpath -o $@ ./cmd/recon

lint:
	test -z "$$(gofmt -l cmd internal tests)"
	$(GO) vet ./...

test:
	$(GO) test -count=1 ./tests/unit/... ./tests/contract/...

integration-test:
	$(GO) test -race -count=1 ./tests/integration/... ./tests/scenarios/...

security:
	python3 scripts/security.py

demo: setup
	python3 scripts/demo.py

report: setup
	python3 scripts/demo.py --out .local/report.json --export-audit .local/audit_bundle.json --export-csv .local/breaks.csv

serve: setup
	$(BIN) serve --data-dir .local/demo-data --calendar fixtures/calendars/nse_bse_2026_v1.json --web-dir web

clean:
	rm -rf .local

ci: lint test integration-test security report
