"""Shared runtime for component adapters (Python 3.9+, standard library only).

An adapter is the only code that knows a sibling component's native interface.
Each lives in adapters/<component>/adapter.py and is invoked as

    python3 adapters/<component>/adapter.py <op>      (request JSON on stdin)

and prints exactly one JSON envelope on stdout:

    {"ok": true,  "component", "op", "result": {...}, "evidence": {...}}
    {"ok": false, "component", "op", "error": {"code", "message", "native"}}

Callers must parse the envelope; a zero exit status alone is never success.
See docs/adapter_authoring.md.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import ipaddress
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Optional

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "orchestrator"))
from platform_contracts import canon  # noqa: E402

ERROR_CODES = {"INVALID_INPUT", "NOT_FOUND", "AMBIGUOUS", "DENIED", "UNAVAILABLE", "UNSUPPORTED", "STALE",
               "CONFLICT", "NOT_BUILT", "NATIVE_ERROR", "CONTRACT_MISMATCH", "INTERNAL"}


class AdapterError(Exception):
    """A domain error reported in the envelope (never a crash)."""

    def __init__(self, code: str, message: str, native: Any = None):
        assert code in ERROR_CODES, code
        super().__init__(message)
        self.code, self.message, self.native = code, message, native


# ----------------------------------------------------------------------------- paths and mode

def mode() -> str:
    m = os.environ.get("TRADING_MODE", "") or "fixture"
    if m not in ("fixture", "paper"):
        raise AdapterError("DENIED", "adapters run in fixture or paper mode only (TRADING_MODE=%r)" % m)
    return m


def sibling_root() -> pathlib.Path:
    return pathlib.Path(os.environ.get("TRADING_INDIA_ROOT") or (ROOT / "..")).resolve()


def component_src(name: str) -> pathlib.Path:
    p = sibling_root() / name
    if not (p / "README.md").exists():
        raise AdapterError("UNAVAILABLE", "component source not found: %s (set TRADING_INDIA_ROOT)" % p)
    return p


def build_dir(name: str) -> pathlib.Path:
    p = pathlib.Path(os.environ.get("IATP_BUILD_DIR") or (ROOT / ".build")) / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def scenario_id() -> str:
    return os.environ.get("IATP_SCENARIO", "india-demo-v1")


def scenario_dir() -> pathlib.Path:
    return ROOT / "fixtures" / "scenarios" / scenario_id()


def run_dir(name: str) -> pathlib.Path:
    """Per-scenario mutable state for one component (projected inputs, journals, daemons)."""
    p = pathlib.Path(os.environ.get("IATP_RUN_DIR") or (ROOT / ".run" / scenario_id())) / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def port(name: str) -> int:
    reg = json.loads((ROOT / "configs" / "ports.json").read_text("utf-8"))
    env = os.environ.get("IATP_PORT_" + name.upper().replace("-", "_"))
    if env:
        return int(env)
    if name not in reg["components"]:
        raise AdapterError("INTERNAL", "no port registered for %s in configs/ports.json" % name)
    return int(reg["components"][name])


# ----------------------------------------------------------------------------- scenario

class Scenario:
    def __init__(self, directory: Optional[pathlib.Path] = None):
        self.dir = directory or scenario_dir()
        self.manifest = self.json("manifest.json")

    def json(self, rel: str) -> Any:
        return json.loads((self.dir / rel).read_text("utf-8"))

    def jsonl(self, rel: str) -> list:
        return [json.loads(line) for line in (self.dir / rel).read_text("utf-8").splitlines() if line]

    def path(self, rel: str) -> pathlib.Path:
        p = self.dir / rel
        if not p.exists():
            raise AdapterError("UNAVAILABLE", "scenario file missing: %s (run `make setup`)" % rel)
        return p

    @property
    def manifest_hash(self) -> str:
        return self.manifest["manifest_hash"]

    @property
    def clock_start(self) -> str:
        return self.manifest["virtual_clock"]["start"]

    def listings(self, effective: Optional[str] = None) -> list:
        """Listings of the latest snapshot whose effective_date <= effective (default: market date)."""
        effective = effective or self.manifest["market_date"]
        snaps = [s for s in self.json("instruments.json")["snapshots"] if s["effective_date"] <= effective]
        if not snaps:
            return []
        return max(snaps, key=lambda s: s["effective_date"])["listings"]


# ----------------------------------------------------------------------------- exact money and time

def paise_to_inr(p: int, places: int = 2) -> str:
    """Exact integer paise -> decimal rupee string with a fixed number of places (>= 2)."""
    if isinstance(p, bool) or not isinstance(p, int):
        raise AdapterError("INVALID_INPUT", "paise must be an integer, got %r" % (p,))
    sign, p = ("-" if p < 0 else ""), abs(p)
    return "%s%d.%02d%s" % (sign, p // 100, p % 100, "0" * (places - 2))


def inr_to_paise(s: Any) -> int:
    """Exact decimal rupee string -> integer paise. Rejects floats and sub-paise precision."""
    if not isinstance(s, str):
        raise AdapterError("CONTRACT_MISMATCH", "rupee amount must be a decimal string, got %r" % (s,))
    try:
        d = decimal.Decimal(s)
    except decimal.InvalidOperation:
        raise AdapterError("CONTRACT_MISMATCH", "bad rupee amount %r" % s)
    scaled = d * 100
    if not d.is_finite() or scaled != scaled.to_integral_value():
        raise AdapterError("CONTRACT_MISMATCH", "rupee amount %r is not a whole number of paise" % s)
    return int(scaled)


def inr_to_micro_str(s: Any) -> str:
    """Decimal rupee string -> fixed 4-place decimal string (platform micro_inr). Rejects finer precision."""
    if not isinstance(s, str):
        raise AdapterError("CONTRACT_MISMATCH", "rupee amount must be a decimal string, got %r" % (s,))
    d = decimal.Decimal(s)
    q = d.quantize(decimal.Decimal("0.0001"))
    if q != d:
        raise AdapterError("CONTRACT_MISMATCH", "rupee amount %r is finer than 10^-4" % s)
    return format(q, "f")


def parse_utc(s: str) -> _dt.datetime:
    if not isinstance(s, str) or not s.endswith("Z"):
        raise AdapterError("INVALID_INPUT", "timestamp must be UTC RFC3339 ending in Z, got %r" % (s,))
    body = s[:-1]
    fmt = "%Y-%m-%dT%H:%M:%S.%f" if "." in body else "%Y-%m-%dT%H:%M:%S"
    if "." in body:
        head, frac = body.split(".")
        body = head + "." + (frac + "000000")[:6]
    return _dt.datetime.strptime(body, fmt).replace(tzinfo=_dt.timezone.utc)


def format_utc(t: _dt.datetime, millis: bool = False) -> str:
    t = t.astimezone(_dt.timezone.utc)
    s = t.strftime("%Y-%m-%dT%H:%M:%S")
    if millis or t.microsecond:
        s += ".%03d" % (t.microsecond // 1000)
    return s + "Z"


class ClockMap:
    """Maps scenario (virtual) time onto the wall clock for components that only read the wall clock.

    wall(t) = wall_anchor + (t - scenario_anchor). Ages and orderings are preserved exactly;
    the mapping is recorded in the evidence so a reviewer can see that translation happened.
    """

    def __init__(self, scenario_now: str, wall_now: Optional[_dt.datetime] = None):
        self.scenario_anchor = parse_utc(scenario_now)
        self.wall_anchor = wall_now or _dt.datetime.now(_dt.timezone.utc)

    def to_wall(self, scenario_ts: str) -> str:
        return format_utc(self.wall_anchor + (parse_utc(scenario_ts) - self.scenario_anchor), millis=True)

    def to_scenario(self, wall_ts: str) -> str:
        return format_utc(self.scenario_anchor + (parse_utc(wall_ts) - self.wall_anchor), millis=True)

    def evidence(self) -> dict:
        return {"clock_translation": {"scenario_anchor": format_utc(self.scenario_anchor), "wall_anchor": format_utc(self.wall_anchor, True)}}


# ----------------------------------------------------------------------------- processes and loopback HTTP

_SECRET_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "API_KEY", "ACCESS_KEY", "KITE_", "UPSTOX_", "ZERODHA_", "DHAN_", "GROWW_")


def clean_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Minimal child environment: no inherited credentials, mode pinned."""
    env = {k: v for k, v in os.environ.items()
           if k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "GOCACHE", "GOMODCACHE", "GOPATH", "GOFLAGS", "GOTOOLCHAIN")}
    env["TRADING_MODE"] = mode()
    for k, v in (extra or {}).items():
        env[k] = str(v)
    return env


def run(cmd: list, *, cwd: Optional[pathlib.Path] = None, env: Optional[Dict[str, str]] = None, stdin: Optional[bytes] = None,
        timeout: float = 60.0, check: bool = True) -> subprocess.CompletedProcess:
    try:
        cp = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env if env is not None else clean_env(),
                            input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AdapterError("UNAVAILABLE", "native command timed out after %ss: %s" % (timeout, cmd[0]))
    except FileNotFoundError:
        raise AdapterError("NOT_BUILT", "native executable missing: %s (run `make setup`)" % cmd[0])
    if check and cp.returncode != 0:
        raise AdapterError("NATIVE_ERROR", "native command failed (rc=%d): %s" % (cp.returncode, cmd[0]),
                           {"stderr": cp.stderr.decode("utf-8", "replace")[-2000:], "stdout": cp.stdout.decode("utf-8", "replace")[-2000:]})
    return cp


def _loopback(url: str) -> None:
    host = urllib.parse.urlparse(url).hostname or ""
    try:
        ok = ipaddress.ip_address(host).is_loopback
    except ValueError:
        ok = False
    if not ok:
        raise AdapterError("DENIED", "adapters may only call loopback addresses, not %r" % host)


def http_json(method: str, url: str, body: Any = None, headers: Optional[Dict[str, str]] = None, timeout: float = 10.0):
    """Loopback-only JSON call. Returns (status, parsed_body_or_text). Never raises on HTTP error status."""
    _loopback(url)
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
    try:
        with opener.open(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        raise AdapterError("UNAVAILABLE", "native service unreachable at %s: %s" % (url, e))
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        return status, raw.decode("utf-8", "replace")


def daemon_info(name: str) -> Optional[dict]:
    f = run_dir(name) / "daemon.json"
    if not f.exists():
        return None
    info = json.loads(f.read_text("utf-8"))
    try:
        os.kill(info["pid"], 0)
    except (OSError, KeyError):
        return None
    return info


def start_daemon(name: str, cmd: list, *, env: Dict[str, str], health_url: str, cwd: Optional[pathlib.Path] = None,
                 wait_seconds: float = 15.0, health_headers: Optional[Dict[str, str]] = None, extra: Optional[dict] = None) -> dict:
    """Start a native long-lived process (idempotent). Its stdout/stderr go to <run_dir>/daemon.log."""
    info = daemon_info(name)
    if info:
        return info
    _loopback(health_url)
    log = open(run_dir(name) / "daemon.log", "ab")
    try:
        proc = subprocess.Popen([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, start_new_session=True)
    except FileNotFoundError:
        raise AdapterError("NOT_BUILT", "native executable missing: %s (run `make setup`)" % cmd[0])
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AdapterError("NATIVE_ERROR", "%s exited during start (rc=%s); see %s" % (name, proc.returncode, log.name))
        try:
            status, _ = http_json("GET", health_url, headers=health_headers, timeout=1.0)
            if status < 500:
                info = {"pid": proc.pid, "health_url": health_url, "started_at": format_utc(_dt.datetime.now(_dt.timezone.utc)), **(extra or {})}
                (run_dir(name) / "daemon.json").write_text(json.dumps(info, indent=1))
                return info
        except AdapterError:
            pass
        time.sleep(0.1)
    proc.terminate()
    raise AdapterError("UNAVAILABLE", "%s did not become healthy within %ss" % (name, wait_seconds))


def stop_daemon(name: str) -> bool:
    info = daemon_info(name)
    f = run_dir(name) / "daemon.json"
    if not info:
        if f.exists():
            f.unlink()
        return False
    try:
        os.killpg(info["pid"], signal.SIGTERM)
    except OSError:
        pass
    for _ in range(50):
        try:
            os.waitpid(info["pid"], os.WNOHANG)  # reap it if this process started it; otherwise it lingers as a zombie
        except OSError:
            pass
        try:
            os.kill(info["pid"], 0)
        except OSError:
            break
        time.sleep(0.1)
    else:
        try:
            os.killpg(info["pid"], signal.SIGKILL)
        except OSError:
            pass
    f.unlink()
    return True


def copy_source(name: str, dest: pathlib.Path, extra_ignore: tuple = ()) -> pathlib.Path:
    """Copy a sibling's source into the flagship build dir. The sibling tree is never written to."""
    if dest.exists():
        shutil.rmtree(dest)
    ignore = shutil.ignore_patterns(".venv", ".local", ".cache", ".authgw", ".tooling", "node_modules", "__pycache__", ".git",
                                    "bin", "out", "build", "reports", ".wheelhouse", ".pytest_cache", ".ruff_cache", *extra_ignore)
    shutil.copytree(component_src(name), dest, ignore=ignore, symlinks=False)
    return dest


def find_python(minimum: tuple = (3, 9)) -> str:
    """Locate an interpreter >= minimum. Order: IATP_PYTHON, the running one, PATH, uv-managed installs."""
    candidates = [os.environ.get("IATP_PYTHON"), sys.executable]
    for v in ("3.13", "3.12", "3.11"):
        candidates.append(shutil.which("python" + v))
    for base in (pathlib.Path.home() / ".local" / "share" / "uv" / "python",):
        if base.is_dir():
            for d in sorted(base.iterdir(), reverse=True):
                for exe in sorted((d / "bin").glob("python3.*")) if (d / "bin").is_dir() else []:
                    if exe.name.count(".") == 1:
                        candidates.append(str(exe))
    for c in candidates:
        if not c:
            continue
        try:
            out = subprocess.run([c, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"], capture_output=True, timeout=10)
            got = tuple(int(x) for x in out.stdout.decode().strip().split("."))
        except Exception:
            continue
        if got >= minimum:
            return c
    raise AdapterError("NOT_BUILT", "no Python >= %d.%d found; set IATP_PYTHON to one" % minimum)


def make_venv(name: str, minimum: tuple = (3, 9), requirements: Optional[list] = None, pip_args: Optional[list] = None) -> pathlib.Path:
    """Create (or reuse) an isolated venv under the build dir and install pinned requirements. Returns its python."""
    venv = build_dir(name) / "venv"
    py = venv / "bin" / "python"
    stamp = venv / ".iatp-stamp"
    want = canon.hash_value({"min": list(minimum), "req": requirements or [], "pip": pip_args or []})
    if py.exists() and stamp.exists() and stamp.read_text() == want:
        return py
    if venv.exists():
        shutil.rmtree(venv)
    run([find_python(minimum), "-m", "venv", str(venv)], timeout=120)
    if requirements or pip_args:
        env = clean_env({"PIP_DISABLE_PIP_VERSION_CHECK": "1"})
        run([str(py), "-m", "pip", "install", "--quiet", *(pip_args or []), *(requirements or [])], env=env, timeout=900)
    stamp.write_text(want)
    return py


def go_build(src: pathlib.Path, package: str, out: pathlib.Path, env_extra: Optional[Dict[str, str]] = None, flags: Optional[list] = None) -> pathlib.Path:
    """Build a Go binary from a copied source tree. GOTOOLCHAIN=auto lets a pinned toolchain resolve from the module cache."""
    out.parent.mkdir(parents=True, exist_ok=True)
    env = clean_env({"GOTOOLCHAIN": os.environ.get("GOTOOLCHAIN", "auto"), "GOFLAGS": "", **(env_extra or {})})
    run(["go", "build", *(flags or []), "-o", str(out), package], cwd=src, env=env, timeout=600)
    return out


# ----------------------------------------------------------------------------- contracts

def platformctl() -> str:
    exe = pathlib.Path(os.environ.get("IATP_BUILD_DIR") or (ROOT / ".build")) / "bin" / "platformctl"
    if not exe.exists():
        raise AdapterError("NOT_BUILT", "platformctl is not built (run `make setup`)")
    return str(exe)


def validate(schema_version: str, doc: Any) -> Any:
    """Validate a canonical document against its platform schema (Go validator). Returns the doc."""
    cp = run([platformctl(), "validate", schema_version], stdin=canon.dumps(doc), check=False, timeout=20)
    if cp.returncode != 0:
        raise AdapterError("CONTRACT_MISMATCH", "%s: %s" % (schema_version, cp.stderr.decode("utf-8", "replace").strip()[:1500]))
    return doc


def tree_revision(name: str) -> str:
    """Pinned git tree hash of the component from component-lock.json ('unpinned' before the lock exists)."""
    lock = ROOT / "component-lock.json"
    if lock.exists():
        for c in json.loads(lock.read_text("utf-8"))["components"]:
            if c["name"] == name:
                return c["tree_hash"]
    return "unpinned"


def file_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------------- dispatcher

SERVING = False          # True inside a long-lived `worker` process (see main)
_drivers: Dict[str, Any] = {}


def drive(cmd: list, env: Dict[str, str], payload: dict, timeout: float = 60.0) -> str:
    """Run a component driver script (a script executed by the component's own interpreter) and return the last line it
    printed. One-shot normally. Inside a `worker` process the driver is kept alive with `--serve` and fed one request per
    line, so the component's imports are paid once; the per-request environment is applied by the driver before it
    builds the component's objects, exactly as a fresh process would see it."""
    if not SERVING:
        cp = run(cmd, env=env, stdin=json.dumps(payload).encode(), timeout=timeout)
        lines = [ln for ln in cp.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
        return lines[-1] if lines else ""
    import select
    key = "\x00".join(str(c) for c in cmd)
    proc = _drivers.get(key)
    if proc is None or proc.poll() is not None:
        try:
            proc = subprocess.Popen([str(c) for c in cmd] + ["--serve"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise AdapterError("NOT_BUILT", "native executable missing: %s (run `make setup`)" % cmd[0])
        _drivers[key] = proc
    try:
        proc.stdin.write((json.dumps({"env": env, "request": payload}) + "\n").encode())
        proc.stdin.flush()
        ready, _, _ = select.select([proc.stdout], [], [], timeout)
        line = proc.stdout.readline() if ready else b""
    except (BrokenPipeError, OSError):
        line = b""
    if not line.strip():
        proc.kill()
        _drivers.pop(key, None)
        raise AdapterError("UNAVAILABLE", "component driver gave no answer within %ss: %s" % (timeout, cmd[-1]))
    return line.decode("utf-8", "replace").strip()


def _handle(component: str, ops: Dict[str, Callable[[dict], Any]], native_schemas: list, contract_version: str, op: str, load_request) -> tuple:
    out: dict = {"ok": False, "component": component, "op": op}
    code = 0
    try:
        request = load_request()
        if not isinstance(request, dict):
            raise AdapterError("INVALID_INPUT", "request must be a JSON object")
        if op == "contract_version":
            result: Any = {"adapter_contract": contract_version, "native_schemas": native_schemas}
        elif op in ops:
            mode()
            result = ops[op](request)
        else:
            raise AdapterError("UNSUPPORTED", "unknown op %r; available: %s" % (op, ", ".join(sorted(list(ops) + ["contract_version"]))))
        extra_evidence = {}
        if isinstance(result, dict) and "_evidence" in result:
            extra_evidence = result.pop("_evidence")
        out.update({"ok": True, "result": result, "evidence": {
            "component_revision": tree_revision(component), "native_schemas": native_schemas, "scenario_id": scenario_id(),
            "input_hash": canon.hash_value(request), "output_hash": canon.hash_value(result), **extra_evidence}})
    except AdapterError as e:
        out["error"] = {"code": e.code, "message": e.message, "native": e.native}
    except canon.CanonError as e:
        out["error"] = {"code": "INVALID_INPUT", "message": "request or result is not canonical JSON: %s" % e, "native": None}
    except Exception as e:  # crash: still a parseable envelope, but non-zero exit
        out["error"] = {"code": "INTERNAL", "message": "%s: %s" % (type(e).__name__, e), "native": {"trace": traceback.format_exc()[-3000:]}}
        code = 1
    return out, code


SERVE_EXCLUDED = ("worker", "build", "project", "start", "stop")


def _serve(component: str, ops: Dict[str, Callable[[dict], Any]], native_schemas: list, contract_version: str) -> None:
    """Long-lived worker: one `{"op", "request"}` JSON object per stdin line, one envelope per stdout line, until EOF.
    Same ops and same envelopes as one-shot invocation; only the interpreter start-up is saved. Ops that build, project
    or manage daemons are refused here so they always run as their own process."""
    global SERVING
    SERVING = True
    wire = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)                      # anything an op (or a child) prints can no longer corrupt the protocol
    sys.stdout = sys.stderr
    for line in sys.stdin:
        if not line.strip():
            continue
        op = ""
        try:
            msg = canon.loads(line)
            op = msg["op"]
            if op in SERVE_EXCLUDED:
                raise AdapterError("UNSUPPORTED", "op %r is not available inside a worker" % op)
            out, _ = _handle(component, ops, native_schemas, contract_version, op, lambda: msg.get("request") or {})
        except AdapterError as e:
            out = {"ok": False, "component": component, "op": op, "error": {"code": e.code, "message": e.message, "native": None}}
        except Exception as e:
            out = {"ok": False, "component": component, "op": op, "error": {"code": "INVALID_INPUT", "message": "bad worker request: %s" % e, "native": None}}
        wire.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
        wire.flush()
    for proc in _drivers.values():
        proc.kill()


def main(component: str, ops: Dict[str, Callable[[dict], Any]], native_schemas: list, contract_version: str) -> None:
    """Entry point for adapter.py. Every adapter gets `contract_version` and the `worker` mode for free and must supply
    `build`, `project`, `health`, `capabilities` and `selftest`."""
    op = sys.argv[1] if len(sys.argv) > 1 else ""
    if op == "worker":
        _serve(component, ops, native_schemas, contract_version)
        sys.exit(0)

    def load_request():
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        return canon.loads(raw) if raw.strip() else {}
    out, code = _handle(component, ops, native_schemas, contract_version, op, load_request)
    sys.stdout.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    sys.exit(code)
