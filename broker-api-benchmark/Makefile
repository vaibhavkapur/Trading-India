# Broker API Performance Benchmark
#
# Everything except `setup` and `vuln` runs offline: Go is told not to touch
# the network (GOPROXY=off) and every run uses synthetic fixtures.

SHELL := /bin/sh
.DEFAULT_GOAL := help

GO      ?= go
BIN     := bin/brokerbench
OUT     ?= reports
DEMO    := $(OUT)/demo
GOOFF   := GOFLAGS=-mod=readonly GOPROXY=off $(GO)
TOOL    := GOFLAGS=-mod=readonly GOPROXY=off $(GO) tool -modfile=tools/go.mod

# staticcheck keeps its cache here so that sandboxed environments work.
export STATICCHECK_CACHE ?= $(CURDIR)/.cache/staticcheck
# A demo or report never runs in anything but fixture mode.
export TRADING_MODE := fixture

DEMO_RUNS := baseline delay-100ms faults missing-timestamps ws-reconnect

.PHONY: help setup build fmt lint fmt-check vet staticcheck secret-scan deps-check fixtures-check \
        test integration-test demo report bench vuln ci clean

help:
	@echo "make setup             download and verify pinned dependencies (needs network once)"
	@echo "make lint              format check, vet, staticcheck, secret scan, dependency and fixture checks"
	@echo "make test              unit, contract and scenario tests with the race detector"
	@echo "make integration-test  real TLS and websocket sockets on 127.0.0.1 (about 40 s)"
	@echo "make demo              deterministic fixture runs and a comparison into $(DEMO)/"
	@echo "make report            validation report, capability matrix, assumptions and benchmarks into $(OUT)/"
	@echo "make bench             benchmarks of the tool itself"
	@echo "make vuln              vulnerability database lookup (needs network)"
	@echo "make ci                lint test integration-test demo report, all offline"

## setup: the only target that downloads anything.
setup:
	$(GO) mod download
	cd tools && $(GO) mod download
	$(GO) mod verify
	$(MAKE) build

build:
	$(GOOFF) build -trimpath -o $(BIN) ./cmd/brokerbench

fmt:
	gofmt -w cmd internal scripts tests

## lint
lint: fmt-check vet staticcheck secret-scan deps-check fixtures-check

fmt-check:
	@out="$$(gofmt -l cmd internal scripts tests)"; if [ -n "$$out" ]; then echo "gofmt needed:"; echo "$$out"; exit 1; fi

vet:
	$(GOOFF) vet ./...
	$(GOOFF) vet -tags integration ./tests/integration/...

staticcheck:
	$(TOOL) staticcheck -tags integration ./...

secret-scan:
	$(GOOFF) run ./scripts/secretscan .

deps-check:
	GO="$(GO)" sh scripts/check-deps.sh

# Every shipped run configuration must validate.
fixtures-check: build
	@for f in fixtures/runs/*.json examples/quick-fixture-run.json; do \
		./$(BIN) validate --config $$f >/dev/null || exit 1; \
	done; echo "fixtures-check: run configurations valid"

## test
test:
	$(GOOFF) test -race -count=1 ./...

integration-test:
	$(GOOFF) test -race -count=1 -tags integration ./tests/integration/...

## demo: byte-reproducible simulated runs plus the comparison that detects
## the injected 100 ms delay.
demo: build
	@mkdir -p $(DEMO)
	@for r in $(DEMO_RUNS); do \
		./$(BIN) run --config fixtures/runs/$$r.json --out $(DEMO) --overwrite --log-level error >/dev/null || exit 1; \
		echo "demo: $(DEMO)/$$r/report.md"; \
	done
	@./$(BIN) compare --baseline $(DEMO)/baseline --candidate $(DEMO)/delay-100ms > $(DEMO)/comparison-delay-100ms.md
	@./$(BIN) compare --baseline $(DEMO)/baseline --candidate $(DEMO)/delay-100ms --format json > $(DEMO)/comparison-delay-100ms.json
	@echo "demo: $(DEMO)/comparison-delay-100ms.md"
	@grep -E '^\| rest-full \| groww \| rtt \| p50 ' $(DEMO)/comparison-delay-100ms.md

## report: machine-readable results and assumptions.
report: demo
	./$(BIN) verify --fixtures fixtures --out $(OUT) --loopback
	./$(BIN) capabilities > $(OUT)/capabilities.json
	./$(BIN) report --run $(DEMO)/baseline --format assumptions > $(OUT)/assumptions.json
	$(MAKE) bench
	@echo "report: $(OUT)/validation-report.md"

bench:
	@mkdir -p $(OUT)
	$(GOOFF) test -run '^$$' -bench . -benchmem -count 1 ./tests/perf/ | tee $(OUT)/benchmarks.txt

## vuln: looks up the Go vulnerability database; not part of offline CI.
vuln:
	$(GO) tool -modfile=tools/go.mod govulncheck -tags integration ./...

ci: lint test integration-test demo report

clean:
	rm -rf bin .cache
