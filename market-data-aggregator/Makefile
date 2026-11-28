GO := $(if $(wildcard .local/go/bin/go),$(CURDIR)/.local/go/bin/go,go)
GOFMT := $(shell $(GO) env GOROOT)/bin/gofmt
export GOTOOLCHAIN := local
export GOPROXY := off
export GOSUMDB := off
export GOWORK := off
export GOENV := off
export GOTELEMETRY := off
export GOCACHE := $(CURDIR)/.cache/go
export GOMODCACHE := $(CURDIR)/.cache/modules
.PHONY: setup lint test integration-test demo stream report security ci
setup:
	@$(GO) version
	@$(GO) build -o .cache/aggregator ./cmd/aggregator
lint:
	@test -z "$$($(GOFMT) -l cmd internal fixtures)"
	$(GO) vet ./...
test:
	$(GO) test ./...
integration-test:
	$(GO) test -count=1 -run 'TestScenario|TestCLI|TestLoad' ./...
demo:
	@$(GO) run ./cmd/aggregator demo
stream:
	@$(GO) run ./cmd/aggregator stream
report:
	@$(GO) run ./cmd/aggregator report out/validation.json
	@echo 'Wrote out/validation.json'
security:
	@python3 scripts/audit.py "$(GO)"
ci: setup lint security test integration-test report
