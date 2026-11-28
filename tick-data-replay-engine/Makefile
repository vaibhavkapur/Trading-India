GO := go
GOFMT := gofmt
export GOTOOLCHAIN := local
export GOPROXY := off
export GOSUMDB := off
export GOWORK := off
export GOENV := off
export GOTELEMETRY := off
export GOCACHE := $(CURDIR)/.cache/go
export GOMODCACHE := $(CURDIR)/.cache/modules

BIN := .cache/replay

.PHONY: setup lint test integration-test security demo report bench fixtures ci clean

setup:
	@mkdir -p .cache out
	@$(GO) version
	@$(GO) build -trimpath -o $(BIN) ./cmd/replay

lint:
	@test -z "$$($(GOFMT) -l cmd internal)" || (echo "Unformatted files:"; $(GOFMT) -l cmd internal; exit 1)
	@$(GO) vet ./...

test:
	@$(GO) test -race -count=1 ./...

integration-test:
	@$(GO) test -race -count=1 -run 'TestScenario|TestContract|TestNoPrivateCaptures' ./...

security:
	@python3 scripts/security.py "$(GO)"

fixtures: setup
	@$(BIN) gen-fixtures --out fixtures/v1 --seed 20261128 --count 40 --date 2026-11-27
	@$(BIN) verify --manifest fixtures/v1/manifest.json
	@$(BIN) verify --manifest fixtures/v1/manifest-bin.json

demo: setup
	@$(BIN) demo --manifest fixtures/v1/manifest.json --faults fixtures/v1/fault-plan.json

report: setup
	@$(BIN) report --manifest fixtures/v1/manifest.json --faults fixtures/v1/fault-plan.json --out out/validation-report.json --bench-events 25000 --bench-seed 20261128

bench:
	@$(GO) test -bench=. -benchmem ./internal/engine

ci: setup lint security test integration-test report

clean:
	@rm -rf .cache out
