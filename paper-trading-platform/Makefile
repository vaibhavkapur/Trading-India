GO := go
GOFMT := $(shell $(GO) env GOROOT)/bin/gofmt
export GOTOOLCHAIN := local
export GOPROXY := off
export GOSUMDB := off
export GOWORK := off
export GOENV := off
export GOTELEMETRY := off
export GOCACHE := $(CURDIR)/.cache/go
export GOMODCACHE := $(CURDIR)/.cache/modules

.PHONY: setup lint security test integration-test demo report serve clean ci

setup:
	@$(GO) version
	@mkdir -p .cache out
	@$(GO) build -o .cache/papertrader ./cmd/papertrader

lint:
	@test -z "$$($(GOFMT) -l cmd internal fixtures tests web)" || (echo "gofmt check failed:" && $(GOFMT) -l cmd internal fixtures tests web && exit 1)
	$(GO) vet ./...

security:
	@python3 scripts/audit.py "$(GO)"

test:
	$(GO) test -count=1 ./tests/unit/... ./tests/contract/...

integration-test:
	$(GO) test -count=1 ./tests/integration/... ./tests/scenarios/...

demo:
	@$(GO) run ./cmd/papertrader demo

report:
	@$(GO) run ./cmd/papertrader report out/validation.json
	@echo "Wrote out/validation.json"

serve:
	@$(GO) run ./cmd/papertrader serve

clean:
	@rm -rf .cache out

ci: setup lint security test integration-test report
