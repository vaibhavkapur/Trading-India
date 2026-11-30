#!/usr/bin/env python3
"""Local stack control for the flagship (fixture mode by default).

  stack.py setup            build every adapter's private copy of its component, flagship binaries, scenario files
  stack.py up               start PostgreSQL, component daemons and the flagship services
  stack.py down             stop everything; state and evidence are preserved
  stack.py status           what is running
  stack.py reset --yes-reset-fixture-data
                            wipe FIXTURE state only (database + component run dirs). Never touches another mode.

Everything binds to 127.0.0.1. Secrets are generated per installation into
.run/secrets.env (0600) and are never printed except the dev login code.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
RUN = ROOT / ".run"
BIN = ROOT / ".build" / "bin"
PIDS = RUN / "pids"
LOGS = RUN / "logs"
# Start order matters only for readability; each daemon is independent.
DAEMONS = ["broker-authentication-gateway", "sebi-algo-compliance-engine", "agentic-trading-platform", "trading-terminal",
           "order-management-system", "multi-broker-trading-gateway", "paper-trading-platform"]
SERVICES = ["coordinator", "worker", "orchestrator", "bff"]


def say(msg: str) -> None:
    print(msg, flush=True)


def load_secrets() -> dict:
    RUN.mkdir(exist_ok=True)
    f = RUN / "secrets.env"
    if not f.exists():
        old = os.umask(0o077)
        try:
            f.write_text("IATP_PG_PASSWORD=%s\nIATP_SERVICE_SECRET=%s\nIATP_APPROVAL_KEY=%s\nIATP_DEV_LOGIN_CODE=%s\n" % (
                secrets.token_hex(16), secrets.token_hex(32), secrets.token_hex(32), secrets.token_hex(6)))
        finally:
            os.umask(old)
    os.chmod(f, 0o600)
    return dict(line.split("=", 1) for line in f.read_text().splitlines() if "=" in line)


def base_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "TMPDIR", "LANG", "GOCACHE", "GOMODCACHE", "GOPATH", "DOCKER_HOST")}
    mode = os.environ.get("TRADING_MODE", "fixture") or "fixture"
    if mode not in ("fixture", "paper"):
        sys.exit("TRADING_MODE=%s is not activated in this release (fixture or paper only; there is no live mode)" % mode)
    env.update(load_secrets())
    env["TRADING_MODE"] = mode
    env["IATP_ROOT"] = str(ROOT)
    env["IATP_SCENARIO"] = os.environ.get("IATP_SCENARIO", "india-demo-v1")
    env["TRADING_INDIA_ROOT"] = str(pathlib.Path(os.environ.get("TRADING_INDIA_ROOT") or (ROOT / "..")).resolve())
    cfg = json.loads((ROOT / "configs" / ("%s.json" % mode)).read_text())
    env["IATP_CROSS_BROKER_COVERAGE"] = os.environ.get("IATP_CROSS_BROKER_COVERAGE", cfg["cross_broker_coverage"])
    env["IATP_AUTOPUMP"] = os.environ.get("IATP_AUTOPUMP", "1" if cfg.get("autopump") else "0")
    for k in ("IATP_PG_PORT", "IATP_ALLOWED_ORIGIN", "IATP_PYTHON", "IATP_LLM_PROVIDER", "IATP_LLM_RECORDINGS", "IATP_ADAPTER_WORKERS"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def adapter(name: str, op: str, env: dict, request: dict | None = None, timeout: float = 1800) -> dict:
    cp = subprocess.run([sys.executable, str(ROOT / "adapters" / name / "adapter.py"), op], input=json.dumps(request or {}).encode(),
                        capture_output=True, env=env, timeout=timeout)
    try:
        return json.loads(cp.stdout.decode())
    except ValueError:
        return {"ok": False, "error": {"code": "INTERNAL", "message": cp.stderr.decode()[-600:]}}


def adapters() -> list:
    return sorted(p.parent.name for p in (ROOT / "adapters").glob("*/adapter.json"))


def must(res: dict, what: str) -> dict:
    if not res.get("ok"):
        sys.exit("%s failed: %s" % (what, json.dumps(res.get("error"))[:800]))
    return res["result"]


def setup(args) -> None:
    env = base_env()
    sib = pathlib.Path(env["TRADING_INDIA_ROOT"])
    if not (sib / "order-management-system").is_dir():
        sys.exit("sibling components not found under %s — set TRADING_INDIA_ROOT to the Trading-India checkout" % sib)
    say("scenario: regenerating generated/ research history and verifying hashes")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_scenario.py"), "--check"], check=True, stdout=subprocess.DEVNULL)
    if not (ROOT / "fixtures" / "scenarios" / env["IATP_SCENARIO"] / "generated" / "bars.csv").exists():
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_scenario.py")], check=True, stdout=subprocess.DEVNULL)
    say("flagship: building Go binaries")
    BIN.mkdir(parents=True, exist_ok=True)
    for cmd in ("platformctl", "coordinator", "worker", "bff"):
        subprocess.run(["go", "build", "-o", str(BIN / cmd), "./cmd/" + cmd], cwd=ROOT, check=True)
    if (ROOT / "component-lock.json").exists():
        say("components: verifying the sibling checkout against component-lock.json")
        cp = subprocess.run([str(BIN / "platformctl"), "lock", "verify"], cwd=ROOT, env=env, capture_output=True, text=True)
        if cp.returncode != 0:
            sys.exit(cp.stderr.strip())
    names = args.components or adapters()
    for i, name in enumerate(names, 1):
        t = time.time()
        res = adapter(name, "build", env)
        say("  [%2d/%d] %-34s %s (%.1fs)" % (i, len(names), name, "built" if res.get("ok") else "FAILED: " + json.dumps(res.get("error"))[:300], time.time() - t))
        if not res.get("ok"):
            sys.exit(1)
    if (ROOT / "web" / "package.json").exists() and not args.components:
        say("web: installing and building the UI")
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=ROOT / "web", check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["npm", "run", "build"], cwd=ROOT / "web", check=True, stdout=subprocess.DEVNULL)
    say("setup complete")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running(name: str) -> int | None:
    f = PIDS / (name + ".pid")
    if f.exists():
        pid = int(f.read_text())
        if alive(pid):
            return pid
        f.unlink()
    return None


def spawn(name: str, cmd: list, env: dict) -> None:
    if running(name):
        return
    PIDS.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / (name + ".log"), "ab")
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    (PIDS / (name + ".pid")).write_text(str(proc.pid))


def wait_http(url: str, seconds: float, name: str) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            opener.open(url, timeout=1)
            return
        except urllib.error.HTTPError:
            return  # it answered: it is up (401/404 are fine)
        except Exception:
            time.sleep(0.2)
    sys.exit("%s did not come up at %s; see %s" % (name, url, LOGS / (name + ".log")))


def postgres(env: dict, action: list) -> None:
    subprocess.run(["docker", "compose", *action], cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def up(args) -> None:
    env = base_env()
    for exe in ("coordinator", "worker", "bff"):
        if not (BIN / exe).exists():
            sys.exit("not built yet: run `make setup` first")
    say("postgres: starting (127.0.0.1:%s)" % env.get("IATP_PG_PORT", "55432"))
    postgres(env, ["up", "-d", "--wait"])
    say("components: projecting the scenario")
    for name in adapters():
        res = adapter(name, "project", env)
        if not res.get("ok"):
            sys.exit("project %s failed: %s" % (name, json.dumps(res.get("error"))[:600]))
    say("components: starting daemons")
    for name in DAEMONS:
        must(adapter(name, "start", env), "start " + name)
    # The auth gateway's handles are created against the running daemon.
    must(adapter("broker-authentication-gateway", "project", env), "project broker-authentication-gateway")
    say("flagship: starting coordinator, research worker, orchestrator and BFF")
    spawn("coordinator", [str(BIN / "coordinator")], env)
    wait_http("http://127.0.0.1:8081/internal/v1/status", 30, "coordinator")
    spawn("worker", [str(BIN / "worker")], env)
    spawn("orchestrator", [sys.executable, "-m", "orchestrator_service"], {**env, "PYTHONPATH": str(ROOT / "orchestrator")})
    wait_http("http://127.0.0.1:8000/healthz", 20, "orchestrator")
    spawn("bff", [str(BIN / "bff")], env)
    wait_http("http://127.0.0.1:8080/api/v1/session", 20, "bff")
    say("")
    say("workstation:      http://127.0.0.1:8080   (mode: %s, synthetic data, no live execution)" % env["TRADING_MODE"])
    say("sign in as:       usr_demo   login code: %s" % env["IATP_DEV_LOGIN_CODE"])
    say("stop with:        make down")


def stop_pid(name: str) -> None:
    pid = running(name)
    if not pid:
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        pass
    for _ in range(60):
        if not alive(pid):
            break
        time.sleep(0.1)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    (PIDS / (name + ".pid")).unlink(missing_ok=True)


def down(args) -> None:
    env = base_env()
    for name in reversed(SERVICES):
        stop_pid(name)
    for name in reversed(DAEMONS):
        adapter(name, "stop", env, timeout=60)
    if not args.keep_postgres:
        try:
            postgres(env, ["stop"])
        except subprocess.CalledProcessError:
            pass
    say("stopped. State and evidence are preserved under .run/ and in the PostgreSQL volume.")


def status(args) -> None:
    env = base_env()
    for name in SERVICES:
        say("%-34s %s" % (name, "running (pid %d)" % running(name) if running(name) else "stopped"))
    for name in DAEMONS:
        res = adapter(name, "health", env, timeout=30)
        say("%-34s %s" % (name, res["result"].get("status") if res.get("ok") else "down (%s)" % res["error"]["code"]))


def reset(args) -> None:
    if not args.yes_reset_fixture_data:
        sys.exit("refusing: pass --yes-reset-fixture-data to wipe FIXTURE state (database iatp_fixture and component run dirs)")
    env = base_env()
    if env["TRADING_MODE"] != "fixture":
        sys.exit("reset only ever applies to fixture mode; TRADING_MODE is %s" % env["TRADING_MODE"])
    if any(running(s) for s in SERVICES):
        sys.exit("stop the stack first (make down)")
    for name in DAEMONS:
        adapter(name, "stop", env, timeout=60)
    postgres(env, ["up", "-d", "--wait"])
    subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "iatp", "-d", "postgres", "-qc",
                    "DROP DATABASE IF EXISTS iatp_fixture WITH (FORCE)"], cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
    scenario_run = RUN / env["IATP_SCENARIO"]
    if scenario_run.exists():
        shutil.rmtree(scenario_run)
    say("fixture state wiped (database iatp_fixture, %s). Other modes were not touched." % scenario_run)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup")
    p.add_argument("components", nargs="*")
    sub.add_parser("up")
    p = sub.add_parser("down")
    p.add_argument("--keep-postgres", action="store_true")
    sub.add_parser("status")
    p = sub.add_parser("reset")
    p.add_argument("--yes-reset-fixture-data", action="store_true")
    args = ap.parse_args()
    {"setup": setup, "up": up, "down": down, "status": status, "reset": reset}[args.cmd](args)


if __name__ == "__main__":
    main()
