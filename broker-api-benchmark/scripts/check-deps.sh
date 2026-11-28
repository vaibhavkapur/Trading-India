#!/bin/sh
# Offline dependency checks. Nothing here contacts a network:
#   1. the module cache matches go.sum (go mod verify);
#   2. go.mod and go.sum are tidy;
#   3. the modules linked into the binary are exactly the reviewed allowlist.
# A vulnerability-database lookup needs the network and is "make vuln".
set -eu
cd "$(dirname "$0")/.."
GO="${GO:-go}"
export GOFLAGS=-mod=readonly GOPROXY=off

"$GO" mod verify
"$GO" mod tidy -diff

linked=$(for os in linux darwin; do
	GOOS=$os "$GO" list -deps -f '{{with .Module}}{{if not .Main}}{{.Path}} {{.Version}}{{end}}{{end}}' ./cmd/...
done | sort -u)
allowed=$(grep -v '^#' scripts/allowed-modules.txt | awk 'NF {print $1 " " $2}' | sort -u)

if [ "$linked" != "$allowed" ]; then
	echo "check-deps: linked modules differ from scripts/allowed-modules.txt" >&2
	echo "--- linked" >&2
	echo "$linked" >&2
	echo "--- allowed" >&2
	echo "$allowed" >&2
	exit 1
fi
if grep -v '^#' scripts/allowed-modules.txt | awk 'NF && NF != 3 {bad = 1} END {exit !bad}'; then
	echo "check-deps: every allowlisted module needs a version and a license" >&2
	exit 1
fi
echo "check-deps: $(echo "$linked" | wc -l | tr -d ' ') linked modules verified against the allowlist"
