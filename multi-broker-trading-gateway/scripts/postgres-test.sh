#!/bin/sh
# Provision a private disposable cluster over a Unix socket.
set -eu
umask 077
: "${GO:=go}"
: "${PGBIN:=}"
if [ -n "${MBTG_TEST_DATABASE_URL:-}" ]; then
    exec "$GO" test -count=1 ./internal/gateway -run '^TestPostgresReplay$'
fi
if [ -n "$PGBIN" ]; then PATH="$PGBIN:$PATH"; export PATH; fi
command -v initdb >/dev/null || { echo 'Set PGBIN to the PostgreSQL bin directory' >&2; exit 1; }
state=$(mktemp -d /tmp/mbtg-pg.XXXXXX)
cleanup() {
    if [ -f "$state/data/postmaster.pid" ]; then pg_ctl -D "$state/data" -m immediate -w stop >/dev/null; fi
    rm -rf "$state"
}
trap cleanup EXIT
initdb -D "$state/data" -U gatewaytest --auth-local=trust --auth-host=reject --no-locale >"$state/init.log"
pg_ctl -D "$state/data" -l "$state/server.log" -o "-k $state -c listen_addresses='' -c unix_socket_permissions=0700" -w start >/dev/null || { cat "$state/server.log" >&2; exit 1; }
MBTG_TEST_DATABASE_URL="host=$state user=gatewaytest dbname=postgres sslmode=disable" "$GO" test -count=1 ./internal/gateway -run '^TestPostgresReplay$' -v
