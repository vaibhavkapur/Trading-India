#!/usr/bin/env bash
# Walks the gateway's HTTP API the way a browser and an operator would, against
# a real listener on loopback, in fixture mode. Offline: every "broker" is the
# synthetic fixture broker served by the gateway itself.
#
#   examples/http-walkthrough.sh            (or: make demo-http)
#
# It starts its own gateway on a temporary data directory, and stops it and
# deletes the directory when it finishes. Needs curl.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${AUTHGW_EXAMPLE_PORT:-18787}"
BASE="http://127.0.0.1:${PORT}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/authgw-walkthrough.XXXXXX")"
JAR="$WORK/cookies.txt"
# A throwaway admin token, made up for this run and never written to disk.
ADMIN="walkthrough-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
SERVER_PID=""

cleanup() {
  if [ -n "$SERVER_PID" ]; then kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT

fail() { echo "FAILED: $*" >&2; echo "--- last lines of the server log ---" >&2; tail -n 15 "$WORK/server.log" >&2 || true; exit 1; }
step() { printf '\n== %s\n' "$*"; }
# field NAME: first string value of a JSON field on stdin.
field() { sed -n "s/.*\"$1\": *\"\([^\"]*\)\".*/\1/p" | head -n 1; }
admin() { curl -sS -m 10 -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' "$@"; }
expect() { # expect LABEL WANT GOT
  if [ "$2" != "$3" ]; then fail "$1: expected '$2', got '$3'"; fi
  printf '   %-62s %s\n' "$1" "$3"
}

step "Build and start the gateway (mode: fixture, $BASE)"
go build -o "$WORK/authgateway" ./cmd/authgateway
env -i PATH="$PATH" HOME="$HOME" \
  TRADING_MODE=fixture AUTHGW_DATA_DIR="$WORK/data" AUTHGW_LISTEN_ADDR="127.0.0.1:${PORT}" \
  AUTHGW_PUBLIC_BASE_URL="$BASE" AUTHGW_ADMIN_TOKEN="$ADMIN" AUTHGW_LOG_LEVEL=debug \
  "$WORK/authgateway" serve >"$WORK/server.out" 2>"$WORK/server.log" &
SERVER_PID=$!
for _ in $(seq 1 50); do
  if curl -fsS -m 2 -o /dev/null "$BASE/healthz" 2>/dev/null; then break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || fail "the gateway exited during start-up"
  sleep 0.2
done
expect "GET /healthz" 200 "$(curl -sS -m 5 -o /dev/null -w '%{http_code}' "$BASE/healthz")"

step "Admin endpoints need the admin token"
expect "GET /v1/accounts without a token" 403 "$(curl -sS -m 5 -o /dev/null -w '%{http_code}' "$BASE/v1/accounts")"

step "Register an account under a local label"
ACCOUNT="$(admin -X POST "$BASE/v1/accounts" -d '{"broker":"upstox","label":"main"}' | field id)"
[ -n "$ACCOUNT" ] || fail "no account ID returned"
echo "   account reference: $ACCOUNT (derived from broker, mode and label; not a broker client ID)"

step "Log in as a browser would: gateway redirect -> broker page -> consent -> callback"
BROKER_PAGE="$(curl -sS -m 10 -c "$JAR" -o /dev/null -w '%{redirect_url}' "$BASE/v1/login/start?account=$ACCOUNT")"
case "$BROKER_PAGE" in "$BASE"/fixture-broker/upstox/*) ;; *) fail "unexpected redirect: $BROKER_PAGE" ;; esac
PAGE="$(curl -sS -m 10 "$BROKER_PAGE")"
ACTION="$(printf '%s' "$PAGE" | sed -n 's/.*<form method="post" action="\([^"]*\)".*/\1/p' | head -n 1)"
REQ="$(printf '%s' "$PAGE" | sed -n 's/.*name="req" value="\([^"]*\)".*/\1/p' | head -n 1)"
[ -n "$ACTION" ] && [ -n "$REQ" ] || fail "no consent form on the broker page"
CALLBACK="$(curl -sS -m 10 -o /dev/null -w '%{redirect_url}' --data-urlencode "req=$REQ" --data-urlencode "decision=approve" "$BASE$ACTION")"
case "$CALLBACK" in "$BASE"/callback/upstox\?*) ;; *) fail "broker redirected somewhere unexpected" ;; esac
expect "callback with the browser's cookie" 200 "$(curl -sS -m 10 -b "$JAR" -o /dev/null -w '%{http_code}' "$CALLBACK")"

step "Failure cases: callbacks the gateway must refuse"
refused() { # refused URL [cookie jar] -> the error code shown on the gateway's error page
  curl -sS -m 10 ${2:+-b "$2"} "$1" | grep -Eo 'SESSION_REPLAYED|INVALID_STATE|NONCE_MISMATCH|CALLBACK_DENIED' | head -n 1
}
expect "the same callback replayed" SESSION_REPLAYED "$(refused "$CALLBACK" "$JAR")"
expect "a callback with a made-up state" INVALID_STATE "$(refused "$BASE/callback/upstox?code=made-up-code-000000&state=made-up-state-0000000000000000" "$JAR")"
# A second login whose callback arrives without the browser's cookie.
PAGE="$(curl -sS -m 10 -L -c "$WORK/other.txt" "$BASE/v1/login/start?account=$ACCOUNT")"
REQ="$(printf '%s' "$PAGE" | sed -n 's/.*name="req" value="\([^"]*\)".*/\1/p' | head -n 1)"
STOLEN="$(curl -sS -m 10 -o /dev/null -w '%{redirect_url}' --data-urlencode "req=$REQ" --data-urlencode "decision=approve" "$BASE$ACTION")"
expect "a callback from a browser without the login cookie" NONCE_MISMATCH "$(refused "$STOLEN")"
expect "the first authorization is unaffected" active "$(admin "$BASE/v1/accounts/$ACCOUNT/token" | field status)"

step "Token metadata: expiry, scopes and mode, never the token"
TOKEN_JSON="$(admin "$BASE/v1/accounts/$ACCOUNT/token")"
expect "token status" active "$(printf '%s' "$TOKEN_JSON" | field status)"
expect "token mode" fixture "$(printf '%s' "$TOKEN_JSON" | field mode)"
if printf '%s' "$TOKEN_JSON" | grep -Eq 'fx(tok|ext|code)-'; then fail "the token endpoint returned a credential"; fi

step "Grant a consumer a read-only handle and ask for decisions"
HANDLE="$(admin -X POST "$BASE/v1/accounts/$ACCOUNT/handles" -d '{"consumer":"reader","scopes":["profile.read"]}' | field id)"
[ -n "$HANDLE" ] || fail "no handle ID returned"
check() { # check METHOD PATH -> decision code, or "allowed"
  admin -X POST "$BASE/v1/handles/$HANDLE/check" \
    -d "{\"mode\":\"fixture\",\"consumer\":\"reader\",\"method\":\"$1\",\"url\":\"$BASE/fixture-broker/upstox$2\"}" \
    | { R="$(cat)"; if printf '%s' "$R" | grep -q '"allowed": *true'; then echo allowed; else printf '%s' "$R" | field code; fi; }
}
expect "GET  /v2/user/profile" allowed "$(check GET /v2/user/profile)"
expect "POST /v2/order/place (outside the handle's scopes)" SCOPE_DENIED "$(check POST /v2/order/place)"
expect "GET  /v2/unknown (an endpoint the gateway cannot classify)" SCOPE_DENIED "$(check GET /v2/unknown)"

step "Read-only capability check"
expect "POST capabilities/refresh" 200 "$(admin -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/accounts/$ACCOUNT/capabilities/refresh")"

step "Revoke: the token, its secret and every handle"
expect "POST revoke" 200 "$(admin -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/accounts/$ACCOUNT/revoke" -d '{"reason":"walkthrough_finished"}')"
expect "GET  /v2/user/profile after revocation" AUTH_REVOKED "$(check GET /v2/user/profile)"
expect "token status after revocation" revoked "$(admin "$BASE/v1/accounts/$ACCOUNT/token" | field status)"

step "Nothing credential-shaped in the logs, the metadata or the audit trail"
kill "$SERVER_PID"; wait "$SERVER_PID" 2>/dev/null || true; SERVER_PID=""
LEAKS=0
for f in "$WORK/server.log" "$WORK/server.out" "$WORK/data/fixture/state.json" "$WORK/data/fixture/audit.jsonl"; do
  [ -f "$f" ] || continue
  if grep -Eq 'fx(tok|ext)-[0-9a-f]{40}|fxcode-[0-9a-f]{24}' "$f" || grep -Fq "$ADMIN" "$f"; then
    echo "   LEAK in $(basename "$f")" >&2; LEAKS=$((LEAKS + 1))
  fi
done
expect "files holding a token, code or the admin token" 0 "$LEAKS"
expect "debug log lines written" yes "$([ -s "$WORK/server.log" ] && echo yes || echo no)"

printf '\nWalkthrough finished: every step matched.\n'
