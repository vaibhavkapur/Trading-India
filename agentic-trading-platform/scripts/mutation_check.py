#!/usr/bin/env python3
"""Check that the tests fail when a safety control is removed.

Each mutation deletes or disables one control in a temporary copy of the
project, then runs that component's tests. A mutation "survives" if the tests
still pass, which would mean the control is not actually tested. The source
tree is never modified.

Three suites: the Go policy gate (``go test ./...``), the Python agent
(``pytest tests/unit tests/contract``) and the approval console
(``vitest run``). A mutation only counts as killed when named tests failed;
if the suite could not build or collect, it is reported as BUILD_FAILED and
counts against the result.

Usage: python3 scripts/mutation_check.py [--suite go|python|web|all] [--json PATH]
Exit status is non-zero unless every mutation was applied and killed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

Mutation = tuple[str, str, str, str]  # (name, file, exact text to find, replacement)

# Files are relative to gate/.
GO_MUTATIONS: list[Mutation] = [
    (
        "approval is not marked consumed on redemption",
        "internal/approval/approval.go",
        "\ta.Status = contract.ApprovalConsumed\n\ta.ConsumedAt = &consumed",
        "\ta.ConsumedAt = &consumed",
    ),
    (
        "approval token MAC is not checked",
        "internal/approval/approval.go",
        "if !hmac.Equal([]byte(presented), []byte(s.mac(a))) {",
        "if false && !hmac.Equal([]byte(presented), []byte(s.mac(a))) {",
    ),
    (
        "approval expiry is not checked",
        "internal/approval/approval.go",
        "if !now.Before(a.ExpiresAt) {",
        "if false && !now.Before(a.ExpiresAt) {",
    ),
    (
        "approved terms are not compared with the stored terms",
        "internal/approval/approval.go",
        "if live := contract.ComputeTermsHash(p); live != a.TermsHash || p.TermsHash != live {",
        "if live := contract.ComputeTermsHash(p); false && (live != a.TermsHash || p.TermsHash != live) {",
    ),
    (
        "approval is not bound to its proposal",
        "internal/approval/approval.go",
        "if a.ProposalID != p.ProposalID {",
        "if false && a.ProposalID != p.ProposalID {",
    ),
    (
        "quantity is left out of the terms hash",
        "internal/contract/hash.go",
        '\t\t"quantity=" + strconv.FormatInt(p.Quantity, 10),\n',
        "",
    ),
    (
        "limit price is left out of the terms hash",
        "internal/contract/hash.go",
        '\t\t"limit_price_paise=" + limit,\n',
        '\t\t"limit_price_paise=" + limit[:0],\n',
    ),
    (
        "scopes are not enforced",
        "internal/gate/service.go",
        "\tif pr.Scopes[scope] {\n\t\treturn nil\n\t}",
        "\tif true || pr.Scopes[scope] {\n\t\treturn nil\n\t}",
    ),
    (
        "policy is not re-evaluated before execution",
        "internal/gate/service.go",
        "\tif dec.Result != contract.ResultAllow {\n\t\te := contract.E(http.StatusConflict, contract.CodePolicyDenied,",
        "\tif false && dec.Result != contract.ResultAllow {\n\t\te := contract.E(http.StatusConflict, contract.CodePolicyDenied,",
    ),
    (
        "a policy-denied proposal can be approved",
        "internal/gate/service.go",
        "if req.Decision == contract.DecisionApprove && rec.Status != contract.ProposalAwaitingApproval {",
        "if false && req.Decision == contract.DecisionApprove && rec.Status != contract.ProposalAwaitingApproval {",
    ),
    (
        "superseding a proposal does not revoke its approval",
        "internal/gate/service.go",
        "\t\t\ta.Status = contract.ApprovalRevoked\n",
        "",
    ),
    (
        "the gate keeps writing with a broken audit chain",
        "internal/gate/service.go",
        '\tif s.degraded == "" {\n\t\treturn nil\n\t}\n\treturn contract.E(http.StatusServiceUnavailable, s.degraded,',
        '\tif true || s.degraded == "" {\n\t\treturn nil\n\t}\n\treturn contract.E(http.StatusServiceUnavailable, s.degraded,',
    ),
    (
        "agent identity on a proposal is not checked",
        "internal/gate/service.go",
        "\tif p.AgentID != pr.ID {",
        "\tif false && p.AgentID != pr.ID {",
    ),
    (
        "agents may write audit events of any type",
        "internal/gate/service.go",
        "\tcase !agentEventType.MatchString(ev.Type):",
        "\tcase false && !agentEventType.MatchString(ev.Type):",
    ),
    (
        "stale quotes are accepted",
        "internal/policy/evaluate.go",
        'add("QUOTE_FRESH", CatFreshness, age <= b.Freshness.MaxQuoteAgeMs,',
        'add("QUOTE_FRESH", CatFreshness, true,',
    ),
    (
        "funds are not checked",
        "internal/policy/evaluate.go",
        'add("SUFFICIENT_FUNDS", CatFunds, ok && need <= pf.AvailableFundsPaise,',
        'add("SUFFICIENT_FUNDS", CatFunds, true || (ok && need <= pf.AvailableFundsPaise),',
    ),
    (
        "the kill switch is ignored",
        "internal/policy/evaluate.go",
        'add("KILL_SWITCH_OFF", CatMode, !in.KillSwitch,',
        'add("KILL_SWITCH_OFF", CatMode, true,',
    ),
    (
        "a missing quote does not block",
        "internal/policy/evaluate.go",
        'add("QUOTE_AVAILABLE", CatFreshness, false, detail, "", "")',
        'add("QUOTE_AVAILABLE", CatFreshness, true, detail, "", "")',
    ),
    (
        "the session check always passes",
        "internal/policy/evaluate.go",
        'add("MARKET_SESSION_OPEN", CatSession, open, why, "", "")',
        'add("MARKET_SESSION_OPEN", CatSession, true || open, why, "", "")',
    ),
    (
        "the instrument name on a proposal is not compared with the master",
        "internal/policy/evaluate.go",
        "\t\ta.Name == b.Name\n",
        "\t\ttrue\n",
    ),
    (
        "the venue places orders without a permit",
        "internal/venue/venue.go",
        "if !permit.Valid() || permit.TermsHash() != req.TermsHash || permit.ClientOrderID() != req.ClientOrderID {",
        "if false {",
    ),
    (
        "the venue order write is not idempotent",
        "internal/venue/venue.go",
        "\tif existing, ok := v.orders[req.ClientOrderID]; ok {\n\t\treturn cloneOrder(existing), nil\n\t}\n\tswitch v.faults.SubmitFault {",
        "\tswitch v.faults.SubmitFault {",
    ),
    (
        "audit event hashes are not verified",
        "internal/audit/audit.go",
        "\t\tcase e.Hash != eventHash(e):",
        "\t\tcase false && e.Hash != eventHash(e):",
    ),
    (
        "audit payloads are not redacted",
        "internal/audit/audit.go",
        "\t\t\tif sensitiveKey.MatchString(k) {",
        "\t\t\tif false && sensitiveKey.MatchString(k) {",
    ),
    (
        "bearer tokens are not required",
        "internal/httpapi/server.go",
        '\t\tif route.Auth == "bearer" {\n\t\t\tpr, authorised = s.authenticate(r)\n\t\t}',
        '\t\tif route.Auth == "bearer" {\n\t\t\tpr, _ = s.authenticate(r)\n\t\t}',
    ),
    (
        "unknown JSON fields are accepted",
        "internal/httpapi/server.go",
        "\tdec.DisallowUnknownFields()\n\tif err := dec.Decode(v); err != nil {\n\t\treturn contract.E(http.StatusBadRequest",
        "\tif err := dec.Decode(v); err != nil {\n\t\treturn contract.E(http.StatusBadRequest",
    ),
    (
        "paper, sandbox and live modes are allowed to start",
        "internal/config/config.go",
        "\tcase contract.ModePaper, contract.ModeSandbox, contract.ModeLiveReadOnly:\n\t\treturn Config{}, fmt.Errorf(",
        '\tcase "never":\n\t\treturn Config{}, fmt.Errorf(',
    ),
]

# Files are relative to the project root.
PYTHON_MUTATIONS: list[Mutation] = [
    (
        "an unknown tool name is served by some allowlisted tool",
        "src/atp_india/tools.py",
        "tool = _TOOLS.get(name) if isinstance(name, str) else None",
        "tool = _TOOLS.get(name, next(iter(_TOOLS.values()))) if isinstance(name, str) else None",
    ),
    (
        "tool arguments are not validated against the tool's schema",
        "src/atp_india/tools.py",
        "args = tool.args.model_validate(arguments)",
        "args = tool.args.model_construct(**arguments)",
    ),
    (
        "the transport allowlist is not enforced",
        "src/atp_india/adapters/http.py",
        "if not any(request.method == method and pattern.fullmatch(path) for method, pattern in self._rules):",
        "if False:",
    ),
    (
        "the transport allowlist ignores the HTTP method",
        "src/atp_india/adapters/http.py",
        "any(request.method == method and pattern.fullmatch(path) for method, pattern in self._rules)",
        "any(pattern.fullmatch(path) for method, pattern in self._rules)",
    ),
    (
        "an ambiguous instrument resolves to the first listing",
        "src/atp_india/domain/resolution.py",
        "    if len(exact) == 1:\n",
        "    if len(exact) >= 1:\n",
    ),
    (
        "amount sizing rounds up and spends more than the user said",
        "src/atp_india/domain/resolution.py",
        "return (amount_paise // price_paise) // lot_size * lot_size",
        "return -(-amount_paise // price_paise) // lot_size * lot_size",
    ),
    (
        "a planner value the request never stated is accepted",
        "src/atp_india/domain/grounding.py",
        "    if stated == expected:\n        return None\n    if expected is None:\n",
        "    if stated == expected or expected is None:\n        return None\n    if expected is None:\n",
    ),
    (
        "a planner value that differs from the request is accepted",
        "src/atp_india/domain/grounding.py",
        '    return Finding(field, "UNGROUNDED_FIELD", f"the planner\'s {label} differs from the one in the request")',
        "    return None",
    ),
    (
        "grounding findings do not stop the agent",
        "src/atp_india/agent.py",
        "        if findings:\n            first = findings[0]\n",
        "        if False and findings:\n            first = findings[0]\n",
    ),
    (
        "a missing product is assumed to be CNC instead of asked",
        "src/atp_india/agent.py",
        "        product = draft.product or selections.product\n",
        '        product = draft.product or selections.product or "CNC"\n',
    ),
    (
        "a non-tradable instrument is proposed",
        "src/atp_india/agent.py",
        "        if not record.tradable:\n",
        "        if False and not record.tradable:\n",
    ),
    (
        "quantity is left out of the Python terms hash",
        "src/atp_india/domain/hashing.py",
        '        f"quantity={p.quantity}",\n',
        "",
    ),
    (
        "floats are accepted in canonical JSON",
        "src/atp_india/domain/hashing.py",
        "if value is None or isinstance(value, (str, bool, int)):",
        "if value is None or isinstance(value, (str, bool, int, float)):",
    ),
    (
        "contracts accept fields they do not define",
        "src/atp_india/domain/models.py",
        '    model_config = ConfigDict(extra="forbid", frozen=True)\n',
        '    model_config = ConfigDict(extra="ignore", frozen=True)\n',
    ),
    (
        "the agent API accepts any bearer token",
        "src/atp_india/api.py",
        'ok = scheme.lower() == "bearer" and hmac.compare_digest(',
        'ok = scheme.lower() == "bearer" or hmac.compare_digest(',
    ),
    (
        "the agent accepts an unimplemented trading mode",
        "src/atp_india/config.py",
        "    if mode in _UNIMPLEMENTED_MODES:\n",
        "    if False and mode in _UNIMPLEMENTED_MODES:\n",
    ),
    (
        "the agent accepts an unrecognised trading mode",
        "src/atp_india/config.py",
        '    if mode != "fixture":\n',
        '    if False and mode != "fixture":\n',
    ),
]

# Files are relative to the project root.
WEB_MUTATIONS: list[Mutation] = [
    (
        "the console proxy answers for a Host that is not loopback",
        "web/server/guard.ts",
        "if (host === undefined || !LOOPBACK_HOSTS.has(host)) {",
        "if (host === undefined) {",
    ),
    (
        "the console proxy forwards requests from another origin",
        "web/server/guard.ts",
        'if (origin !== undefined && origin !== `http://${header(facts, "host")}`) {',
        "if (false) {",
    ),
    (
        "the console proxy forwards cross-site requests",
        "web/server/guard.ts",
        'if (site !== undefined && site !== "same-origin" && !(site === "none" && method === "GET")) {',
        "if (false) {",
    ),
    (
        "the console proxy forwards POSTs that lack the console header",
        "web/server/guard.ts",
        'if (header(facts, CONSOLE_HEADER) !== "1") {',
        "if (false) {",
    ),
    (
        "the console proxy runs with a trading mode other than fixture",
        "web/server/proxy.ts",
        'if (mode !== "fixture") {',
        "if (false) {",
    ),
    (
        "the console proxy accepts an upstream that is not on this machine",
        "web/server/proxy.ts",
        'if (url.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(host)) {',
        'if (url.protocol !== "http:") {',
    ),
    (
        "quantity is left out of the browser's terms hash",
        "web/src/terms.ts",
        '    `quantity=${integer(p.quantity, "quantity")}`,\n',
        "",
    ),
    (
        "the browser accepts integers it cannot represent exactly",
        "web/src/terms.ts",
        'if (typeof value !== "number" || !Number.isSafeInteger(value)) {',
        'if (typeof value !== "number") {',
    ),
    (
        "a terms-hash mismatch is reported as verified",
        "web/src/terms.ts",
        "    return computed === p.terms_hash\n",
        "    return true\n",
    ),
    (
        "approval is offered before the terms are verified",
        "web/src/components/ProposalPanel.tsx",
        "const canDecide = awaiting && verified !== null && blockedReason === null && !working;",
        "const canDecide = awaiting && blockedReason === null && !working;",
    ),
    (
        "approval is offered while the gate is unhealthy or stopped",
        "web/src/components/ProposalPanel.tsx",
        "const canDecide = awaiting && verified !== null && blockedReason === null && !working;",
        "const canDecide = awaiting && verified !== null && !working;",
    ),
    (
        "approval does not need the confirmation tick",
        "web/src/components/ProposalPanel.tsx",
        "disabled={!canDecide || !confirmed}",
        "disabled={!canDecide}",
    ),
    (
        "a submitted proposal can still be revised",
        "web/src/components/ProposalPanel.tsx",
        'view.status !== "SUBMITTED" && view.status !== "SUPERSEDED" && (',
        'view.status !== "SUPERSEDED" && (',
    ),
    (
        "the console treats a gate that is not a fixture paper gate as usable",
        "web/src/App.tsx",
        'if (health.mode !== "fixture" || health.environment !== "PAPER_SIMULATED") {',
        "if (false) {",
    ),
    (
        "the console ignores the kill switch",
        "web/src/App.tsx",
        "if (health.kill_switch) return",
        "if (false) return",
    ),
]

ANSI = re.compile(r"\x1b\[[0-9;]*m")
Run = tuple[bool, str]


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> Run:
    proc = subprocess.run(
        command,
        cwd=cwd,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0, ANSI.sub("", proc.stdout + proc.stderr)


def go_tests(work: Path) -> Run:
    return _run(["go", "test", "-count=1", "./..."], work / "gate")


def python_tests(work: Path) -> Run:
    python = ROOT / ".venv" / "bin" / "python"
    command = [str(python), "-m", "pytest", "tests/unit", "tests/contract", "-q", "-p", "no:cacheprovider"]
    return _run(command, work, {"PYTHONPATH": str(work / "src"), "PYTHONDONTWRITEBYTECODE": "1"})


def web_tests(work: Path) -> Run:
    return _run(["node_modules/.bin/vitest", "run"], work / "web", {"NO_COLOR": "1", "CI": "1"})


def go_failures(output: str) -> tuple[list[str], bool]:
    failing = {line.split()[2] for line in output.splitlines() if line.startswith("--- FAIL:")}
    return sorted(failing), "[build failed]" in output or "[setup failed]" in output


def python_failures(output: str) -> tuple[list[str], bool]:
    failing = {line.split()[1] for line in output.splitlines() if line.startswith("FAILED ")}
    broken = bool(re.search(r"^ERROR |errors? during collection", output, re.MULTILINE))
    return sorted(failing), broken


def web_failures(output: str) -> tuple[list[str], bool]:
    # One "FAIL  file > suite > test" line per failed test in vitest's summary.
    failing = {m.group(1).strip() for m in re.finditer(r"^\s*FAIL\s+(.+ > .+)$", output, re.MULTILINE)}
    broken = "Failed Suites" in output or "Unhandled Error" in output
    return sorted(failing), broken


def copy_tree(work: Path, names: list[str]) -> None:
    ignore = shutil.ignore_patterns("node_modules", "dist", "__pycache__", ".pytest_cache")
    for name in names:
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, work / name, ignore=ignore)
        else:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, work / name)


class Suite:
    def __init__(
        self,
        name: str,
        mutations: list[Mutation],
        base: str,
        copies: list[str],
        tests: Callable[[Path], Run],
        failures: Callable[[str], tuple[list[str], bool]],
        missing: Callable[[], str | None],
    ) -> None:
        self.name, self.mutations, self.base, self.copies = name, mutations, base, copies
        self.tests, self.failures, self.missing = tests, failures, missing


def _need(tool: str) -> Callable[[], str | None]:
    return lambda: None if shutil.which(tool) else f"{tool} is not installed"


def _need_path(path: Path, hint: str) -> Callable[[], str | None]:
    return lambda: None if path.exists() else f"{path.relative_to(ROOT)} is missing; {hint}"


SUITES = {
    "go": Suite(
        "go", GO_MUTATIONS, "gate", ["gate", "fixtures", "config"], go_tests, go_failures, _need("go")
    ),
    "python": Suite(
        "python",
        PYTHON_MUTATIONS,
        "",
        [
            "src",
            "tests",
            "scripts",
            "fixtures",
            "config",
            "examples",
            "pyproject.toml",
            ".env.example",
            "web/src/testdata",
            "web/server/proxy.ts",
            "gate/internal/config/config.go",
        ],
        python_tests,
        python_failures,
        _need_path(ROOT / ".venv" / "bin" / "python", "run `make setup` first"),
    ),
    "web": Suite(
        "web",
        WEB_MUTATIONS,
        "",
        ["web", "fixtures"],
        web_tests,
        web_failures,
        _need_path(ROOT / "web" / "node_modules" / ".bin" / "vitest", "run `make setup` first"),
    ),
}


def run_suite(suite: Suite) -> list[dict[str, object]] | None:
    """Apply each mutation of one suite; ``None`` if the unmodified tests fail."""
    results: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix=f"atp-mutation-{suite.name}-") as tmp:
        work = Path(tmp) / "project"
        copy_tree(work, suite.copies)
        if suite.name == "web":
            # Dependencies are shared read-only with the real tree rather than copied.
            (work / "web" / "node_modules").symlink_to(ROOT / "web" / "node_modules")

        ok, output = suite.tests(work)
        if not ok:
            print(
                f"[{suite.name}] the unmodified tests fail; fix them before checking mutations",
                file=sys.stderr,
            )
            print(output[-3000:], file=sys.stderr)
            return None

        for name, rel, find, replace in suite.mutations:
            path = work / suite.base / rel
            original = path.read_text(encoding="utf-8")
            record: dict[str, object] = {"suite": suite.name, "mutation": name, "file": rel}
            if original.count(find) != 1:
                record["outcome"] = "NOT_APPLIED"
                results.append(record)
                print(
                    f"NOT APPLIED  [{suite.name}] {name} ({rel}: expected one match, found {original.count(find)})"
                )
                continue
            path.write_text(original.replace(find, replace), encoding="utf-8")
            try:
                passed, output = suite.tests(work)
            finally:
                path.write_text(original, encoding="utf-8")
            failing, broken = suite.failures(output)
            if passed:
                outcome = "SURVIVED"
            elif broken or not failing:
                outcome = "BUILD_FAILED"
            else:
                outcome = "KILLED"
            record.update(outcome=outcome, failing_tests=failing)
            results.append(record)
            note = f"  [{len(failing)} tests failed]" if outcome == "KILLED" else ""
            print(f"{outcome:<12} [{suite.name}] {name}{note}")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--suite", choices=[*SUITES, "all"], default="all")
    parser.add_argument("--json", type=Path, help="write a machine-readable result here")
    args = parser.parse_args()

    started = time.monotonic()
    chosen = list(SUITES.values()) if args.suite == "all" else [SUITES[args.suite]]
    results: list[dict[str, object]] = []
    skipped: dict[str, str] = {}
    for suite in chosen:
        reason = suite.missing()
        if reason is None:
            outcome = run_suite(suite)
            if outcome is None:
                reason = "the unmodified tests fail"
            else:
                results += outcome
        if reason is not None:
            skipped[suite.name] = reason
            print(f"[{suite.name}] not run: {reason}", file=sys.stderr)

    def count(outcome: str, suite: str | None = None) -> int:
        return sum(r["outcome"] == outcome and suite in (None, r["suite"]) for r in results)

    summary = {
        "schema_version": "2.0",
        "total": len(results),
        "killed": count("KILLED"),
        "survived": count("SURVIVED"),
        "not_applied": count("NOT_APPLIED"),
        "build_failed": count("BUILD_FAILED"),
        "suites": {
            s.name: {
                "command": {
                    "go": "go test -count=1 ./...",
                    "python": "pytest tests/unit tests/contract",
                    "web": "vitest run",
                }[s.name],
                "total": sum(r["suite"] == s.name for r in results),
                "killed": count("KILLED", s.name),
                "survived": count("SURVIVED", s.name),
                "not_applied": count("NOT_APPLIED", s.name),
                "build_failed": count("BUILD_FAILED", s.name),
                "skipped": skipped.get(s.name),
            }
            for s in chosen
        },
        "duration_seconds": round(time.monotonic() - started, 1),
        "results": results,
    }
    print(
        f"\n{summary['killed']}/{summary['total']} mutations killed, {summary['survived']} survived, "
        f"{summary['not_applied']} not applied, {summary['build_failed']} did not build"
        + (f"; suites not run: {', '.join(skipped)}" if skipped else "")
    )
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    complete = bool(results) and not skipped and summary["killed"] == summary["total"]
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
