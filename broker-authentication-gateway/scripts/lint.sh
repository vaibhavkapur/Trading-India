#!/usr/bin/env bash
# Formatting, static analysis, dependency checks and secret scanning.
#
#   scripts/lint.sh [RESULTS.jsonl]
#
# Runs offline. Each check prints one line and, when a results file is given,
# appends {"check","status","detail"} to it as a JSON line; `make report`
# includes those in the validation report. A tool that is not installed is
# recorded as "skipped", never as a pass. Exits 1 if any check fails.
set -uo pipefail
cd "$(dirname "$0")/.."

OUT="${1:-}"
if [ -n "$OUT" ]; then mkdir -p "$(dirname "$OUT")"; : >"$OUT"; fi
FAILED=0
# The checks must not reach the network: no module downloads, no toolchain
# downloads, no checksum-database lookups.
export GOPROXY=off GOTOOLCHAIN=local

json_escape() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
record() { # record CHECK STATUS DETAIL
  local detail
  detail="$(printf '%s' "$3" | tr '\n\t' '  ' | cut -c1-400)"
  printf '%-22s %-8s %s\n' "$1" "$2" "$detail"
  if [ -n "$OUT" ]; then
    printf '{"check":"%s","status":"%s","detail":"%s"}\n' "$1" "$2" "$(json_escape "$detail")" >>"$OUT"
  fi
  if [ "$2" = fail ]; then FAILED=1; fi
}
# run CHECK DETAIL-ON-PASS COMMAND...: pass when the command succeeds.
run() {
  local name="$1" ok="$2" output
  shift 2
  if output="$("$@" 2>&1)"; then record "$name" pass "$ok"; else record "$name" fail "$(printf '%s' "$output" | tail -n 5)"; fi
}
# optional TOOL DETAIL-ON-PASS COMMAND...: skipped when TOOL is not installed.
optional() {
  local tool="$1"
  if command -v "$tool" >/dev/null 2>&1; then run "$@"; else record "$tool" skipped "not installed; this check did not run"; fi
}

# --- formatting -------------------------------------------------------------
unformatted="$(gofmt -l . 2>&1 | grep -v '^\.authgw/' || true)"
if [ -z "$unformatted" ]; then record gofmt pass "all Go files formatted"; else record gofmt fail "not gofmt-clean: $unformatted"; fi

# --- static analysis --------------------------------------------------------
run go-vet "go vet ./... (core module)" go vet ./...
if (cd postgres && go list -deps ./... >/dev/null 2>&1); then
  run go-vet-postgres "go vet ./... (postgres module)" sh -c 'cd postgres && go vet ./...'
else
  record go-vet-postgres skipped "the postgres module's dependencies are not in the module cache (make setup-postgres); not vetted"
fi
optional staticcheck "staticcheck ./..." staticcheck ./...
optional golangci-lint "golangci-lint run" golangci-lint run ./...

# --- dependencies -----------------------------------------------------------
third_party="$(go list -m all 2>/dev/null | tail -n +2)"
if [ -z "$third_party" ]; then
  record core-dependencies pass "the core module requires no third-party modules (standard library only)"
else
  record core-dependencies fail "the core module must stay dependency-free; found: $third_party"
fi
run go-mod-verify "go mod verify (core module)" go mod verify
if command -v govulncheck >/dev/null 2>&1; then
  # govulncheck needs its vulnerability database, which is a network fetch
  # unless GOVULNDB points at a local copy.
  if [ -n "${GOVULNDB:-}" ]; then run govulncheck "govulncheck ./... against $GOVULNDB" govulncheck ./...
  else record govulncheck skipped "installed, but GOVULNDB is not set to a local database and lint runs offline; this check did not run"; fi
else
  record govulncheck skipped "not installed; this check did not run. The core module has no third-party dependencies; the postgres module's (pgx) are unscanned"
fi

# --- secrets ----------------------------------------------------------------
run secretscan "project secret scan: no credential-shaped strings or runtime secret files, .gitignore covers runtime data" go run ./cmd/secretscan --root .
optional gitleaks "gitleaks detect --no-git" gitleaks detect --no-git --source . --no-banner --redact
if [ -f .env ]; then record env-file fail "a .env file exists in the project directory"; else record env-file pass "no .env file in the project directory"; fi

# --- generated files --------------------------------------------------------
run generated-files "docs/broker-matrix.md and .env.example match their generators" sh -c '
  go run ./cmd/authgateway brokers --markdown | cmp -s - docs/broker-matrix.md &&
  go run ./cmd/authgateway env --example | cmp -s - .env.example'

exit "$FAILED"
