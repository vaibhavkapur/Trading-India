#!/usr/bin/env bash
# Builds the validation report: runs the test suite, the benchmarks and the
# lint checks, then has the gateway assemble reports/validation-report.json,
# reports/validation-report.md and reports/demo-transcript.txt.
#
#   scripts/report.sh            (or: make report)
#
# Offline. Raw tool output goes to reports/raw/ (git-ignored). The report's
# verdict is "pass" only if every required scenario, every test, every lint
# check that is installed and every demo step passed; anything missing makes
# it "incomplete" and this script exits non-zero.
#
# Set AUTHGW_REPORT_POSTGRES=1 to also run the opt-in PostgreSQL store tests
# (see docs/runbook.md; they start a real local PostgreSQL and the first run
# downloads it). Without it the report says the PostgreSQL store was not
# exercised.
set -uo pipefail
cd "$(dirname "$0")/.."

RAW=reports/raw
mkdir -p "$RAW"
rm -f "$RAW"/tests.json "$RAW"/bench.txt "$RAW"/lint.jsonl "$RAW"/postgres-tests.json
export GOPROXY=off GOTOOLCHAIN=local

echo "== tests: go test -race -count=1 -json ./..."
go test -race -count=1 -json ./... >"$RAW/tests.json" 2>"$RAW/tests.stderr"
echo "   exit $?"

echo "== benchmarks: go test -run '^\$' -bench . -benchmem -benchtime 200x ./gateway/ ./internal/vault/"
go test -run '^$' -bench . -benchmem -benchtime 200x ./gateway/ ./internal/vault/ >"$RAW/bench.txt" 2>&1
echo "   exit $?"

echo "== lint and scans: scripts/lint.sh"
bash scripts/lint.sh "$RAW/lint.jsonl" | sed 's/^/   /'

ARGS=(--out reports --tests "$RAW/tests.json" --bench "$RAW/bench.txt" --lint "$RAW/lint.jsonl")
if [ "${AUTHGW_REPORT_POSTGRES:-}" = 1 ]; then
  echo "== PostgreSQL store (opt-in): scripts/postgres-test.sh"
  bash scripts/postgres-test.sh -json >"$RAW/postgres-tests.json" 2>"$RAW/postgres-tests.stderr"
  echo "   exit $?"
  ARGS+=(--postgres-tests "$RAW/postgres-tests.json")
fi

echo "== report"
go run ./cmd/authgateway report "${ARGS[@]}"
