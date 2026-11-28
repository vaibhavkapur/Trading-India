#!/bin/sh
# Disposable fixture database, reachable only via docker exec.
set -eu
image=${IM_PG_IMAGE:-postgres@sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea}
box=$(docker run --pull=never --rm -d --network none --tmpfs /var/lib/postgresql/data -e POSTGRES_HOST_AUTH_METHOD=trust "$image")
scratch=$(mktemp -d)
finish() {
    docker stop -t 2 "$box" >/dev/null
    rm -f "$scratch/psql"
    rmdir "$scratch"
}
trap finish EXIT
trap 'exit 1' INT TERM
export IM_TEST_BOX="$box"
cat > "$scratch/psql" <<'WRAPPER'
#!/bin/sh
exec docker exec -i "$IM_TEST_BOX" psql -U postgres -d postgres "$@"
WRAPPER
chmod 700 "$scratch/psql"
i=0
until docker exec "$box" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do
    i=$((i+1))
    [ "$i" -lt 40 ] || exit 1
    sleep 1
done
export IM_PSQL="$scratch/psql"
python3 scripts/report.py --isolated-postgres --out .local/postgres-report.json
