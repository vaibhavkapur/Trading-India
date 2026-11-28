#!/usr/bin/env bash
# Runs the PostgreSQL store's tests against a real PostgreSQL server. Opt-in:
# it is not part of `make test`, `make ci` or the offline report.
#
#   scripts/postgres-test.sh [extra `go test` flags]     (or: make integration-test-postgres)
#
# Two ways to provide the server:
#
#   (default)  start an embedded PostgreSQL 16 on loopback for the duration of
#       the tests. The first run downloads the PostgreSQL binaries (from Maven
#       Central, cached in .authgw/pgtest/) and the postgres module's Go
#       dependencies, so it needs network access once. Later runs are offline.
#
#   AUTHGW_TEST_POSTGRES_DSN=postgres://...  with  AUTHGW_TEST_POSTGRES_DESTRUCTIVE=1
#       use a database you run yourself. The tests DROP and recreate the
#       schemas authgw_fixture, authgw_paper, authgw_sandbox and
#       authgw_live_read_only. Never point this at a gateway's real database.
#
# The DSN is never printed.
set -euo pipefail
cd "$(dirname "$0")/.."

CACHE="$PWD/.authgw"
mkdir -p "$CACHE/pgtest"
if [ -z "${AUTHGW_TEST_POSTGRES_DSN:-}" ]; then
  export AUTHGW_TEST_EMBEDDED_POSTGRES=1
  export AUTHGW_TEST_EMBEDDED_POSTGRES_DIR="$CACHE/pgtest"
fi
cd postgres
exec go test -count=1 "$@" ./...
