"""Measure the exact fixture script in twenty independent, durable databases."""
import json
import platform
import statistics
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
samples = []
for _ in range(20):
    report = json.loads(subprocess.check_output([ROOT / "build/oms", "report"]))
    assert all(report["checks"].values())
    samples.append(report["workload_duration_us"])
samples.sort()
print(json.dumps({
    "schema_version": 1, "workload_sha256": report["workload_sha256"],
    "steps_per_sample": len(report["outcomes"]), "samples": len(samples),
    "condition": "Sequential, one fresh SQLite WAL database per run, synchronous FULL. "
                 "Duration covers fixture commands, reports and worker claims. "
                 "Process start, schema creation and replay are outside the timed interval.",
    "environment": report["environment"], "os_release": platform.release(),
    "unit": "microseconds per fixture script", "median": statistics.median(samples),
    "p95_nearest_rank": samples[18], "observations": samples,
}, indent=2))
