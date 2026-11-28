SHELL := /bin/sh
# An optional toolchain already installed in the portfolio can also serve offline builds.
GO := $(shell if [ "$$(GOTOOLCHAIN=local go version 2>/dev/null | cut -d' ' -f3)" = go1.27.4 ]; then command -v go; elif [ -x ../market-data-aggregator/.local/go/bin/go ]; then echo ../market-data-aggregator/.local/go/bin/go; else echo go; fi)
GOFMT := $(dir $(shell command -v $(GO)))gofmt
export GOTOOLCHAIN := local
export GOPROXY := off
export GOSUMDB := off
export GOWORK := off
export GOCACHE := $(CURDIR)/.cache/go-build
export GOMODCACHE := $(CURDIR)/.cache/go-mod
export GOTELEMETRY := off
.PHONY: setup lint test integration-test demo report metrics security ci
setup:
	@test "$$($(GO) version | cut -d' ' -f3)" = go1.27.4 || { echo 'Install Go 1.27.4 or set GO=/absolute/path/to/go' >&2; exit 1; }
	@mkdir -p out
	$(GO) build -o out/monitor ./cmd/monitor
lint:
	@files=$$($(GOFMT) -l cmd internal) && { [ -z "$$files" ] || { echo "$$files" >&2; exit 1; }; }
	$(GO) vet ./...
test:
	$(GO) test ./...
integration-test: setup
	python3 scripts/integration.py out/monitor
demo: setup
	@out/monitor replay
report: setup
	@out/monitor replay -out out/report.json
metrics: setup
	@out/monitor replay -format prometheus -out out/monitor.prom
security:
	python3 scripts/audit.py $(GO)
ci: lint test integration-test security report metrics
