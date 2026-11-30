#!/usr/bin/env bash
# Single-command offline demo: build if needed, reset FIXTURE state, start the stack, run the cash-equity
# walkthrough on synthetic data, stop. No broker, exchange or model is contacted.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PY:-python3}"
if [ ! -x .build/bin/coordinator ] || [ ! -d web/dist ]; then
  "$PY" scripts/stack.py setup
fi
"$PY" scripts/stack.py down --keep-postgres >/dev/null 2>&1 || true
"$PY" scripts/stack.py reset --yes-reset-fixture-data >/dev/null
"$PY" scripts/stack.py up >/dev/null
trap '"$PY" scripts/stack.py down >/dev/null 2>&1 || true' EXIT
"$PY" scripts/demo.py "${1:-cash}"
