"""Start the compiled policy gate on a free loopback port, with throwaway state."""

from __future__ import annotations

import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from types import TracebackType

import httpx

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BINARY = ROOT / "bin" / "policy-gate"

# Fixed, public fixture credentials for throwaway gates. They guard nothing:
# the gate they open is bound to loopback, holds synthetic data and is deleted
# when the run ends.
AGENT_TOKEN = "fixture-agent-token"  # noqa: S105
APPROVER_TOKEN = "fixture-approver-token"  # noqa: S105
ADMIN_TOKEN = "fixture-admin-token"  # noqa: S105
APPROVAL_SECRET = "fixture-approval-signing-secret"  # noqa: S105


class GateStartError(RuntimeError):
    pass


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class GateProcess:
    """A policy gate subprocess. Use as a context manager."""

    def __init__(
        self,
        binary: Path = DEFAULT_BINARY,
        *,
        data_dir: Path | None = None,
        clock: str = "frozen",
        fixture_now: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        if not binary.is_file():
            raise GateStartError(f"{binary} does not exist; run `make build` first")
        self._binary = binary
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        if data_dir is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="atp-gate-")
            data_dir = Path(self._tmp.name)
        self.data_dir = data_dir
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._clock = clock
        self._fixture_now = fixture_now
        self._extra_env = extra_env or {}
        self._proc: subprocess.Popen[bytes] | None = None
        self._log = (self.data_dir / "gate.log").open("wb")

    def env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "TRADING_MODE": "fixture",
            "GATE_ADDR": f"127.0.0.1:{self.port}",
            "GATE_DATA_DIR": str(self.data_dir / "state"),
            "GATE_FIXTURES_DIR": str(ROOT / "fixtures"),
            "GATE_POLICY_FILE": str(ROOT / "config" / "policy.v1.json"),
            "GATE_FEES_FILE": str(ROOT / "config" / "fees.synthetic.v1.json"),
            "GATE_AGENT_TOKEN": AGENT_TOKEN,
            "GATE_APPROVER_TOKEN": APPROVER_TOKEN,
            "GATE_ADMIN_TOKEN": ADMIN_TOKEN,
            "GATE_APPROVAL_SECRET": APPROVAL_SECRET,
            "FIXTURE_CLOCK": self._clock,
        }
        if self._fixture_now:
            env["FIXTURE_NOW"] = self._fixture_now
        env.update(self._extra_env)
        return env

    def start(self) -> GateProcess:
        # The binary path is fixed by this repository and the environment is
        # built above; nothing here comes from user input.
        self._proc = subprocess.Popen(
            [str(self._binary)], env=self.env(), stdout=self._log, stderr=subprocess.STDOUT
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise GateStartError(f"the gate exited with code {self._proc.returncode}: {self.log_tail()}")
            try:
                if httpx.get(f"{self.url}/healthz", timeout=0.5, trust_env=False).status_code == 200:
                    return self
            except httpx.HTTPError:
                time.sleep(0.02)
        self.stop()
        raise GateStartError(f"the gate did not become healthy: {self.log_tail()}")

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        self._proc = None

    def restart(self) -> GateProcess:
        """Stop and start again on the same state directory and port."""
        self.stop()
        return self.start()

    def log_tail(self, lines: int = 20) -> str:
        self._log.flush()
        text = (self.data_dir / "gate.log").read_text(errors="replace")
        return "\n".join(text.splitlines()[-lines:])

    def log_text(self) -> str:
        self._log.flush()
        return (self.data_dir / "gate.log").read_text(errors="replace")

    def __enter__(self) -> GateProcess:
        return self.start()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.stop()
        self._log.close()
        if self._tmp is not None:
            self._tmp.cleanup()
