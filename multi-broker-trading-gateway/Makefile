# Prefer the verified SDK when it is already installed in Go's toolchain cache.
# An explicit GO override always wins. All discovery stays local.
SDK_ENV := $(shell GOTOOLCHAIN=local go env GOMODCACHE GOHOSTOS GOHOSTARCH)
CACHED_GO := $(word 1,$(SDK_ENV))/golang.org/toolchain@v0.0.1-go1.27.4.$(word 2,$(SDK_ENV))-$(word 3,$(SDK_ENV))/bin/go
GO ?= $(if $(wildcard $(CACHED_GO)),$(CACHED_GO),go)
export GO
export GOTOOLCHAIN := local
export GOPROXY := off
export GOFLAGS := -mod=vendor
GOCACHE ?= $(CURDIR)/.cache/go-build
export GOCACHE

.PHONY: setup lint test integration-test postgres-test demo report security ci serve
setup:
	$(GO) build -o bin/gateway ./cmd/gateway
lint:
	@test -z "$$(gofmt -l adapter cmd internal fixtures)" || { gofmt -l adapter cmd internal fixtures; exit 1; }
	$(GO) vet ./...
test:
	$(GO) test -race ./...
integration-test:
	$(GO) test -count=1 -v ./internal/gateway -run 'Test(HTTP|WebSocket|Concurrent|Crash|Restart|BrokerRead|Sandbox|Mode)'
postgres-test:
	sh scripts/postgres-test.sh
demo: setup
	@bin/gateway demo
report: setup
	@mkdir -p reports
	@bin/gateway demo > reports/validation.json.tmp && mv reports/validation.json.tmp reports/validation.json
	@echo 'Wrote reports/validation.json'
security:
	python3 scripts/security.py
ci: lint security test integration-test report
serve: setup
	bin/gateway serve
