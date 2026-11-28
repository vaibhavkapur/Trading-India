#!/bin/sh
# Use the pinned compiler directly so offline builds do not contact the checksum service.
set -eu
pin=$(cat .go-version)
if [ "$(GOTOOLCHAIN=local go env GOVERSION)" = "go$pin" ]; then
    exec env GOTOOLCHAIN=local go "$@"
fi
cache=$(GOTOOLCHAIN=local go env GOMODCACHE)
platform=$(GOTOOLCHAIN=local go env GOHOSTOS)-$(GOTOOLCHAIN=local go env GOHOSTARCH)
compiler="$cache/golang.org/toolchain@v0.0.1-go$pin.$platform/bin/go"
if [ -x "$compiler" ]; then
    exec env GOTOOLCHAIN=local "$compiler" "$@"
fi
echo "Install Go $pin, or cache it once with GOTOOLCHAIN=go$pin go version." >&2
exit 1
