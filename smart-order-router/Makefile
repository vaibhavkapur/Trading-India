GO := go
GOFMT := $(shell $(GO) env GOROOT)/bin/gofmt
export GOTOOLCHAIN := local
export GOPROXY := off
export GOSUMDB := off
export GOWORK := off
export GOTELEMETRY := off
export GOCACHE := $(CURDIR)/.cache/go
export GOMODCACHE := $(CURDIR)/.cache/modules

.PHONY: setup lint security test integration-test demo replay report ci clean

setup:
	@$(GO) version
	@mkdir -p .cache out
	@$(GO) build -o .cache/sor ./cmd/sor

lint:
	@unformatted="$$($(GOFMT) -l cmd internal tests)"; \
	if [ -n "$$unformatted" ]; then \
		echo "Unformatted Go files:"; echo "$$unformatted"; exit 1; \
	fi
	$(GO) vet ./...

security:
	@python3 scripts/audit.py "$(GO)"

test:
	$(GO) test -count=1 ./internal/... ./tests/unit/... ./tests/contract/...

integration-test:
	$(GO) test -count=1 ./tests/integration/... ./tests/scenarios/...

demo: setup
	@./.cache/sor demo

replay: setup
	@./.cache/sor replay

report: setup
	@./.cache/sor report out/validation.json

ci: setup lint security test integration-test report

clean:
	@rm -rf .cache out
