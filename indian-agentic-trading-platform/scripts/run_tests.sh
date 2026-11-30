#!/usr/bin/env bash
# Single-command test runner: contracts, unit and invariant tests, every adapter against its real component,
# the end-to-end suite and the deterministic replay check, then the evidence report.
#   --all   also run the browser tests (needs Google Chrome), the restore drill, agent evals, security checks and SBOM
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -x .build/bin/coordinator ]; then
  make setup
fi
if [ "${1:-}" = "--all" ]; then
  make ci
else
  make contracts test integration-test e2e replay-check report
fi
