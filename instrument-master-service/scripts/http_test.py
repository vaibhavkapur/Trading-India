"""Verify the loopback listener sees new commits without a service restart."""
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT/".local/imaster"


def verify(directory):
    env = dict(os.environ, IM_STORE="file", TRADING_MODE="fixture", IM_DATA_DIR=directory,
               IM_ADDR="127.0.0.1:0")
    server = subprocess.Popen([BIN, "serve"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(server.stderr, selectors.EVENT_READ)
            if not selector.select(5):
                raise RuntimeError("server did not announce its listening address")
            event = json.loads(server.stderr.readline())
        if event["msg"] != "listening":
            raise RuntimeError(event)
        base = "http://"+event["addr"]
        client = build_opener(ProxyHandler({}))

        def get(path, status):
            try:
                response = client.open(base+path, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                assert response.status == status and response.headers["X-Request-ID"]
                return json.load(response)

        get("/health", 503)
        for day, symbol in [("20", "OLDFIX"), ("27", "NEWFIX")]:
            manifest = ROOT / ("fixtures/2026-11-"+day) / "manifest.json"
            subprocess.run([BIN, "apply", manifest], env=env, check=True,
                           capture_output=True, timeout=10)
            entry = get("/v1/mappings?broker=zerodha&token=77&as_of=2026-11-27", 200)
            assert entry["candidates"][0]["symbol"] == symbol
        assert get("/health", 200)["snapshots"] == 2
        assert get("/v1/instruments?symbol=LOTUSFIX", 409)["error"]["code"] == "AMBIGUOUS_LOOKUP"
        assert get("/v1/metrics", 200)["requests_by_outcome"]["SOURCE_UNAVAILABLE"] == 1
    finally:
        server.terminate()
        server.communicate(timeout=8)
    assert server.returncode == 0


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run the verification with Python assertions enabled")
    with tempfile.TemporaryDirectory() as directory:
        verify(directory)
    print("HTTP listener, concurrent refresh visibility and shutdown passed")
