.PHONY: setup lint test integration-test demo report build clean

BIN := ./bin/compliance-engine

setup:
	@go version
	@go mod tidy
	@mkdir -p bin reports .local-state
	@echo "Setup complete (zero external Go dependencies; offline-ready)."

build:
	@mkdir -p bin
	@go build -o $(BIN) ./cmd/compliance-engine

lint:
	@echo "==> Checking gofmt..."
	@unformatted=$$(gofmt -l cmd internal tests); \
	if [ -n "$$unformatted" ]; then \
		echo "Files need gofmt: $$unformatted"; \
		exit 1; \
	fi
	@echo "==> Running go vet..."
	@go vet ./...
	@echo "==> Running offline security, dependency & secret scan..."
	@python3 ./scripts/security_scan.py .

test:
	@echo "==> Running unit and contract tests (with -race)..."
	@go test -race -v ./tests/unit/... ./tests/contract/...

integration-test:
	@echo "==> Running integration and scenario tests (with -race)..."
	@go test -race -v ./tests/integration/... ./tests/scenarios/...

demo: build
	@$(BIN) demo -fixtures ./fixtures

report: build
	@$(BIN) report -fixtures ./fixtures -out ./reports

clean:
	@rm -rf bin reports .local-state
