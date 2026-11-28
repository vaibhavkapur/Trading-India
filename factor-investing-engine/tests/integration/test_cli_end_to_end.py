"""End-to-end runs of the command-line interface over the committed fixture dataset.

Every test starts a fresh interpreter, the way `make demo` and `make report` do.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import polars as pl
import pytest

from conftest import CONFIG_PATH, FIXTURES_DIR, ROOT
from factor_engine.adapters.fixture_generator import write_dataset
from factor_engine.adapters.fixture_io import MANIFEST_FILE, TABLE_FILES

pytestmark = pytest.mark.integration

REPORT_FILES = [
    "report.json",
    "report.md",
    "run_metadata.json",
    "nav.parquet",
    "weights.parquet",
    "trades.parquet",
    "attribution.parquet",
    "factor_observations.parquet",
    "rankings.parquet",
]


def run_cli(
    *args: str, env: Optional[Dict[str, str]] = None, program: Optional[str] = None
) -> subprocess.CompletedProcess[str]:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONHASHSEED": "0",
        "POLARS_MAX_THREADS": "4",
        **(env or {}),
    }
    command = (
        [sys.executable, "-c", program] if program else [sys.executable, "-m", "factor_engine"]
    )
    return subprocess.run(  # noqa: S603 - fixed interpreter and arguments, no shell
        [*command, *args],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def error_of(completed: subprocess.CompletedProcess[str]) -> Dict[str, Any]:
    """The error document the CLI prints on stderr (after any JSON log lines)."""
    start = completed.stderr.rindex('{\n  "error"')
    document: Dict[str, Any] = json.loads(completed.stderr[start:])["error"]
    return document


def copy_fixtures(destination: Path) -> Path:
    target = destination / "fixtures"
    shutil.copytree(FIXTURES_DIR, target)
    return target


@pytest.fixture(scope="module")
def first_run(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    out = tmp_path_factory.mktemp("report_a")
    completed = run_cli("report", "--output-dir", str(out))
    return {"out": out, "completed": completed}


@pytest.fixture(scope="module")
def second_run(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    out = tmp_path_factory.mktemp("report_b")
    completed = run_cli("report", "--output-dir", str(out))
    return {"out": out, "completed": completed}


# --- the happy path ----------------------------------------------------------------------------


def test_report_run_succeeds_and_writes_every_output(first_run: Dict[str, Any]) -> None:
    completed, out = first_run["completed"], first_run["out"]
    assert completed.returncode == 0, completed.stderr[-2000:]
    printed = json.loads(completed.stdout)
    assert printed["state"] == "succeeded" and printed["failed_checks"] == []
    assert sorted(printed["files"]) == sorted(REPORT_FILES)
    assert sorted(p.name for p in out.iterdir()) == sorted([*REPORT_FILES, "status.json"])
    assert printed["summary"]["scenario_checks_passed"] == 5

    report = load(out / "report.json")
    assert report["report_id"] == printed["report_id"]
    assert report["trading_mode"] == "fixture"
    assert all(check["passed"] for check in report["scenario_checks"])
    assert len(report["failure_scenarios"]) == 5
    assert all(scenario["passed"] for scenario in report["failure_scenarios"])
    assert (out / "report.md").read_text(encoding="utf-8").startswith("# Factor engine report")


def test_status_file_and_command_describe_the_run(first_run: Dict[str, Any]) -> None:
    out = first_run["out"]
    status = load(out / "status.json")
    assert status["state"] == "succeeded" and status["command"] == "report"
    assert status["error"] is None and sorted(status["outputs"]) == sorted(REPORT_FILES)
    assert status["started_at"] <= status["finished_at"]

    completed = run_cli("status", "--output-dir", str(out))
    assert completed.returncode == 0
    assert json.loads(completed.stdout) == status


def test_run_metadata_records_workload_seed_environment_and_timings(
    first_run: Dict[str, Any],
) -> None:
    out = first_run["out"]
    metadata = load(out / "run_metadata.json")
    status = load(out / "status.json")
    assert metadata["run_id"] == status["run_id"]
    assert metadata["failed_checks"] == []
    assert metadata["duration_seconds"] > 0

    environment = metadata["environment"]
    assert set(environment) >= {"python", "platform", "machine", "numpy", "polars", "duckdb"}
    assert environment["python"] == ".".join(str(v) for v in sys.version_info[:3])
    workload = metadata["workload"]
    manifest = load(FIXTURES_DIR / MANIFEST_FILE)
    assert workload["dataset_id"] == manifest["dataset_id"]
    assert workload["seed"] == manifest["generator"]["seed"]
    assert workload["sessions"] == manifest["coverage"]["sessions"]
    assert workload["instruments"] == manifest["coverage"]["instruments"]
    assert workload["simulations"] == 11  # baseline, gross of costs and nine variants

    metrics = metadata["metrics"]
    assert metrics["counters"]["simulations.completed"] == 11
    assert metrics["counters"]["rebalances.executed"] == 11 * 60
    assert metrics["counters"]["checks.failed"] == 0
    assert metrics["counters"]["checks.total"] == 10
    assert metrics["counters"]["failure_scenarios.refused"] == 5
    assert 0.9 < metrics["gauges"]["source.price_cell_coverage"] <= 1.0
    for stage in ("stage.load_and_validate_inputs", "stage.simulation_total", "stage.report"):
        assert metrics["timers_seconds"][stage]["total"] > 0

    report_bytes = (out / "report.json").read_bytes()
    assert metadata["report_sha256"] == hashlib.sha256(report_bytes).hexdigest()
    for name, rows in metadata["table_rows"].items():
        assert pl.read_parquet(out / name).height == rows > 0


def test_logs_are_json_lines_sharing_the_run_id(first_run: Dict[str, Any]) -> None:
    completed, out = first_run["completed"], first_run["out"]
    run_id = load(out / "status.json")["run_id"]
    records = [json.loads(line) for line in completed.stderr.splitlines()]
    assert {r["run_id"] for r in records} == {run_id}
    events = [r["event"] for r in records]
    assert events[0] == "run_started" and events[-1] == "run_finished"
    assert "inputs_validated" in events
    assert events.count("simulation_completed") == 11


def test_report_is_byte_for_byte_reproducible(
    first_run: Dict[str, Any], second_run: Dict[str, Any]
) -> None:
    assert second_run["completed"].returncode == 0
    first, second = first_run["out"], second_run["out"]
    assert (first / "report.json").read_bytes() == (second / "report.json").read_bytes()
    assert (first / "report.md").read_bytes() == (second / "report.md").read_bytes()
    for name in REPORT_FILES:
        if name.endswith(".parquet"):
            assert pl.read_parquet(first / name).equals(pl.read_parquet(second / name)), name
    # Only the run metadata differs: it holds the correlation ID and timings.
    assert load(first / "status.json")["run_id"] != load(second / "status.json")["run_id"]
    assert (
        load(first / "run_metadata.json")["report_sha256"]
        == load(second / "run_metadata.json")["report_sha256"]
    )


def test_exported_tables_reconcile_with_the_report(first_run: Dict[str, Any]) -> None:
    out = first_run["out"]
    report = load(out / "report.json")
    nav = pl.read_parquet(out / "nav.parquet")
    trades = pl.read_parquet(out / "trades.parquet")
    weights = pl.read_parquet(out / "weights.parquet")
    attribution = pl.read_parquet(out / "attribution.parquet")

    costs = report["costs_and_turnover"]
    assert trades["total_cost_paise"].sum() == costs["total_cost_paise"]
    assert trades.height == costs["trades"]
    assert trades["notional_paise"].sum() == costs["traded_notional_paise"]

    capital = report["milestones"]["M4_rebalance_costs_benchmarks"]["initial_capital_paise"]
    final_nav = nav["nav_paise"][-1]
    assert capital + attribution["price_pnl_paise"].sum() - costs["total_cost_paise"] == final_nav
    assert report["summary"]["final_nav_inr"] == f"{final_nav // 100}.{final_nav % 100:02d}"

    per_portfolio = weights.group_by("portfolio_id").agg(pl.col("weight_ppm").sum())
    assert per_portfolio.height == report["summary"]["rebalances"]
    assert per_portfolio["weight_ppm"].max() <= 1_000_000


def test_demo_prints_every_milestone_and_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "never_created"
    completed = run_cli(
        "demo", "--output-dir", str(out), env={"FACTOR_ENGINE_LOG_LEVEL": "WARNING"}
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    assert completed.stderr == ""
    text = completed.stdout
    for marker in ("[M1]", "[M2]", "[M3]", "[M4]", "[M5]", "Scenario checks", "Failure scenarios"):
        assert marker in text
    assert text.count("Baseline:") == 4  # M1-M4 each name the stage they are compared against
    assert text.count("[PASS]") == 10 and "[FAIL]" not in text
    assert "Not investment advice" in text
    assert not out.exists()


def test_health_reports_inputs_without_running_the_pipeline() -> None:
    completed = run_cli("health")
    assert completed.returncode == 0
    health = json.loads(completed.stdout)
    assert health["status"] == "ok" and health["trading_mode"] == "fixture"
    assert health["network_access"] == "none (fixture mode)"
    assert health["data_quality"]["last_price_date"] == health["data_quality"]["last_session"]
    assert len(health["capabilities"]) == 5


def test_report_runs_with_the_network_stack_disabled(tmp_path: Path) -> None:
    """Replace the socket entry points before the engine is imported: any attempt to reach
    the network, including name resolution, would raise and fail the run."""
    program = (
        "import socket, sys\n"
        "def refuse(*args, **kwargs):\n"
        "    raise RuntimeError('network access attempted')\n"
        "socket.socket = socket.create_connection = socket.getaddrinfo = refuse\n"
        "from factor_engine.cli import main\n"
        "sys.exit(main(sys.argv[1:]))\n"
    )
    completed = run_cli("report", "--output-dir", str(tmp_path / "out"), program=program)
    assert completed.returncode == 0, completed.stderr[-2000:]
    assert "network access attempted" not in completed.stderr
    assert load(tmp_path / "out" / "status.json")["state"] == "succeeded"


def test_fixture_dataset_regenerates_identically(tmp_path: Path) -> None:
    check = run_cli("generate-fixtures", "--check")
    assert check.returncode == 0
    assert json.loads(check.stdout)["reproduced"] is True

    written = run_cli("generate-fixtures", "--out", str(tmp_path / "regenerated"))
    assert written.returncode == 0
    committed = load(FIXTURES_DIR / MANIFEST_FILE)
    regenerated = load(tmp_path / "regenerated" / MANIFEST_FILE)
    assert regenerated["dataset_id"] == committed["dataset_id"]
    assert regenerated["tables"] == committed["tables"]
    assert regenerated["cost_schedule"] == committed["cost_schedule"]


def test_assumptions_command_checks_the_committed_document(tmp_path: Path) -> None:
    assert run_cli("assumptions", "--check", "docs/assumptions.md").returncode == 0
    stale = tmp_path / "assumptions.md"
    stale.write_text("# Assumptions\n\nout of date\n", encoding="utf-8")
    completed = run_cli("assumptions", "--check", str(stale))
    assert completed.returncode == 2 and "out of date" in completed.stderr
    assert run_cli("assumptions", "--write", str(stale)).returncode == 0
    assert run_cli("assumptions", "--check", str(stale)).returncode == 0
    assert run_cli("assumptions").stdout == stale.read_text(encoding="utf-8")


# --- failure paths: every one stops with a specific exit code and a failed status --------------


def failed_report(
    tmp_path: Path, *args: str, env: Optional[Dict[str, str]] = None
) -> subprocess.CompletedProcess[str]:
    return run_cli("report", "--output-dir", str(tmp_path / "out"), *args, env=env)


def assert_failed(
    tmp_path: Path, completed: subprocess.CompletedProcess[str], code: str, exit_code: int
) -> Dict[str, Any]:
    assert completed.returncode == exit_code, completed.stderr[-2000:]
    error = error_of(completed)
    assert error["code"] == code
    status = load(tmp_path / "out" / "status.json")
    assert status["state"] == "failed" and status["error"]["code"] == code
    assert status["finished_at"] is not None and status["outputs"] == []
    assert not (tmp_path / "out" / "report.json").exists()  # no partial report
    follow_up = run_cli("status", "--output-dir", str(tmp_path / "out"))
    assert follow_up.returncode == 4
    return error


def test_status_without_any_run_is_unknown(tmp_path: Path) -> None:
    completed = run_cli("status", "--output-dir", str(tmp_path))
    assert completed.returncode == 3
    assert json.loads(completed.stdout)["state"] == "unknown"


def test_unimplemented_trading_mode_fails_closed(tmp_path: Path) -> None:
    for mode in ("live_read_only", "paper", "sandbox"):
        completed = failed_report(tmp_path, env={"TRADING_MODE": mode})
        error = assert_failed(tmp_path, completed, "MISSING_CAPABILITY", 13)
        assert error["details"]["implemented"] == ["fixture"]
    unknown = failed_report(tmp_path, env={"TRADING_MODE": "live"})
    assert_failed(tmp_path, unknown, "CONFIG_INVALID", 12)


def test_missing_fixture_directory_is_source_unavailable(tmp_path: Path) -> None:
    completed = failed_report(tmp_path, "--fixtures-dir", str(tmp_path / "absent"))
    assert_failed(tmp_path, completed, "SOURCE_UNAVAILABLE", 16)


def test_missing_table_is_source_unavailable(tmp_path: Path) -> None:
    fixtures = copy_fixtures(tmp_path)
    (fixtures / TABLE_FILES["fundamentals"]).unlink()
    completed = failed_report(tmp_path, "--fixtures-dir", str(fixtures))
    assert_failed(tmp_path, completed, "SOURCE_UNAVAILABLE", 16)


def test_tampered_prices_are_invalid_input(tmp_path: Path) -> None:
    fixtures = copy_fixtures(tmp_path)
    path = fixtures / TABLE_FILES["prices"]
    prices = pl.read_parquet(path)
    prices.with_columns(
        pl.when(pl.int_range(pl.len()) == 1_000)
        .then(pl.col("close_paise") + 5)
        .otherwise(pl.col("close_paise"))
        .alias("close_paise")
    ).write_parquet(path)
    completed = failed_report(tmp_path, "--fixtures-dir", str(fixtures))
    error = assert_failed(tmp_path, completed, "INVALID_INPUT", 10)
    assert error["details"] == {"table": "prices"}


def test_altered_cost_schedule_is_invalid_input(tmp_path: Path) -> None:
    fixtures = copy_fixtures(tmp_path)
    path = fixtures / "cost_schedule.json"
    schedule = load(path)
    schedule["entries"][1]["brokerage"] = "0.0001"  # a valid schedule, but not the recorded one
    path.write_text(json.dumps(schedule), encoding="utf-8")
    completed = failed_report(tmp_path, "--fixtures-dir", str(fixtures))
    assert_failed(tmp_path, completed, "INVALID_INPUT", 10)


def test_dataset_not_declared_synthetic_is_permission_denied(tmp_path: Path) -> None:
    fixtures = copy_fixtures(tmp_path)
    manifest = load(fixtures / MANIFEST_FILE)
    manifest["synthetic"] = False
    (fixtures / MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    completed = failed_report(tmp_path, "--fixtures-dir", str(fixtures))
    assert_failed(tmp_path, completed, "PERMISSION_DENIED", 15)


def test_incompatible_dataset_schema_version_is_a_schema_mismatch(tmp_path: Path) -> None:
    fixtures = copy_fixtures(tmp_path)
    manifest = load(fixtures / MANIFEST_FILE)
    manifest["input_schema_version"] = "2.0.0"
    (fixtures / MANIFEST_FILE).write_text(json.dumps(manifest), encoding="utf-8")
    completed = failed_report(tmp_path, "--fixtures-dir", str(fixtures))
    assert_failed(tmp_path, completed, "SCHEMA_MISMATCH", 11)


def test_prices_that_stop_before_the_calendar_are_stale_input(tmp_path: Path) -> None:
    """A self-consistent dataset whose price feed ends ten sessions early."""
    tables = {name: pl.read_parquet(FIXTURES_DIR / file) for name, file in TABLE_FILES.items()}
    cutoff = tables["sessions"]["trade_date"].sort()[-10]
    tables["prices"] = tables["prices"].filter(pl.col("trade_date") < cutoff)
    fixtures = tmp_path / "stale"
    write_dataset(fixtures, tables, seed=1)
    completed = failed_report(tmp_path, "--fixtures-dir", str(fixtures))
    error = assert_failed(tmp_path, completed, "STALE_INPUT", 14)
    assert error["details"]["source"] == "prices"
    assert error["details"]["last_date"] < error["details"]["last_session"]


def write_config(tmp_path: Path, transform: Any) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(transform(CONFIG_PATH.read_text(encoding="utf-8")), encoding="utf-8")
    return path


def test_invalid_configuration_is_rejected_before_any_data_is_read(tmp_path: Path) -> None:
    unknown_key = write_config(tmp_path, lambda text: text + '\n[execution]\nbroker = "x"\n')
    completed = failed_report(tmp_path, "--config", str(unknown_key))
    assert_failed(tmp_path, completed, "CONFIG_INVALID", 12)

    missing = failed_report(tmp_path, "--config", str(tmp_path / "absent.toml"))
    assert_failed(tmp_path, missing, "SOURCE_UNAVAILABLE", 16)


def test_infeasible_constraints_are_refused(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        lambda text: text.replace("top_n = 20", "top_n = 10").replace(
            "buffer_rank = 30", "buffer_rank = 15"
        ),
    )
    completed = failed_report(tmp_path, "--config", str(config))
    assert_failed(tmp_path, completed, "INFEASIBLE_CONSTRAINTS", 18)


def test_decision_time_before_the_close_is_a_lookahead_violation(tmp_path: Path) -> None:
    config = write_config(
        tmp_path,
        lambda text: text.replace('decision_time_ist = "15:30"', 'decision_time_ist = "09:15"'),
    )
    completed = failed_report(tmp_path, "--config", str(config))
    assert_failed(tmp_path, completed, "LOOKAHEAD_VIOLATION", 17)


def test_deadline_stops_the_run_and_records_why(tmp_path: Path) -> None:
    completed = failed_report(tmp_path, "--deadline-seconds", "0.05")
    error = assert_failed(tmp_path, completed, "DEADLINE_EXCEEDED", 20)
    assert error["details"]["deadline_seconds"] == 0.05
    events: List[str] = [
        json.loads(line)["event"]
        for line in completed.stderr.splitlines()
        if line.startswith('{"') and '"event"' in line
    ]
    assert events[-1] == "run_failed"


def test_a_successful_rerun_replaces_a_failed_status(tmp_path: Path) -> None:
    failed = failed_report(tmp_path, "--fixtures-dir", str(tmp_path / "absent"))
    assert failed.returncode == 16
    succeeded = run_cli("report", "--output-dir", str(tmp_path / "out"))
    assert succeeded.returncode == 0
    assert load(tmp_path / "out" / "status.json")["state"] == "succeeded"
    assert run_cli("status", "--output-dir", str(tmp_path / "out")).returncode == 0
