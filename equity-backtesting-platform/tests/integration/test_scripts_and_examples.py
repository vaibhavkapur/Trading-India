"""The scripts behind the make targets, and the examples."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(relative: str):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def secret_scan():
    return _load("scripts/secret_scan.py")


# Built from pieces so that this file does not itself contain anything the scan flags.
KEY_WORD = "api" + "_key"
URL = "postgres://" + "user:" + "hunter22" + "@db.internal/x"
ASSIGNMENT = KEY_WORD + ' = "' + "q7Zk29LmPw84XyTn" + '"'
SAMPLES = {
    "private_key": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "aws_access_key_id": "id = AKIA" + "ABCDEFGHIJKLMNOP",
    "github_token": "ghp_" + "a" * 40,
    "json_web_token": "eyJ" + "a" * 12 + ".eyJ" + "b" * 12 + ".sig",
    "url_with_password": URL,
    "credential_assignment": ASSIGNMENT,
}


@pytest.mark.parametrize("rule", sorted(SAMPLES))
def test_each_rule_catches_its_kind_of_secret(secret_scan, tmp_path, monkeypatch, rule):
    (tmp_path / "notes.txt").write_text("harmless line\n" + SAMPLES[rule] + "\n")
    monkeypatch.setattr(secret_scan, "ROOT", tmp_path)

    assert secret_scan.scan() == [{"file": "notes.txt", "line": 2, "rule": rule}]


def test_placeholders_marked_lines_and_generated_directories_are_not_flagged(
    secret_scan, tmp_path, monkeypatch
):
    secret = SAMPLES["credential_assignment"]
    (tmp_path / "config.py").write_text(
        KEY_WORD
        + ' = "<your-key-goes-here>"\n'
        + KEY_WORD
        + ' = "${API_KEY_FROM_ENV}"\n'
        + secret
        + "  # secret-scan: allow\n"
        + "token_count = 12\n"
    )
    for skipped in (".venv-other", "runs", "data"):
        (tmp_path / skipped).mkdir()
        (tmp_path / skipped / "leak.txt").write_text(secret + "\n")
    monkeypatch.setattr(secret_scan, "ROOT", tmp_path)

    assert secret_scan.scan() == []


def test_a_real_env_file_is_a_finding_and_the_example_may_only_name_known_settings(
    secret_scan, tmp_path, monkeypatch
):
    (tmp_path / ".env").write_text("TRADING_MODE=fixture\n")
    (tmp_path / ".env.example").write_text("# comment\nTRADING_MODE=fixture\nBROKER_PIN=\n")
    monkeypatch.setattr(secret_scan, "ROOT", tmp_path)

    assert {"file": ".env", "line": 0, "rule": "env_file_present"} in secret_scan.scan()
    assert secret_scan.env_example_findings() == [
        {"file": ".env.example", "line": 3, "rule": "unexpected_setting"}
    ]


def test_the_project_itself_is_clean(secret_scan):
    assert secret_scan.scan() == []
    assert secret_scan.env_example_findings() == []


def test_the_lock_file_holds_only_exact_pins_and_covers_what_is_imported(tmp_path):
    check_lock = _load("scripts/check_lock.py")
    pins = check_lock.read_lock(ROOT / "requirements.lock")

    assert {"polars", "duckdb", "pytest", "ruff"} <= set(pins)
    assert check_lock.normalise("Typing_Extensions") == "typing-extensions"
    loose = tmp_path / "loose.lock"
    loose.write_text("polars>=1.0\n")
    with pytest.raises(SystemExit):
        check_lock.read_lock(loose)


def test_the_custom_strategy_example_runs_and_verifies(capsys, tmp_path):
    example = _load("examples/custom_strategy.py")

    assert example.main(["--out", str(tmp_path / "runs")]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["verified"] is True and summary["reconciled"] is True
    assert summary["strategy"]["name"] == "calmest_names"
    assert summary["strategy"]["params"] == {"every": 15, "hold": 3, "lookback": 30}
    assert summary["fills"] > 0
    assert (Path(summary["run_dir"]) / "report.md").exists()


def test_the_failure_demo_sees_every_failure_refused():
    completed = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "failure_demo.py")],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )

    assert completed.returncode == 0, completed.stdout[-2000:]
    document = json.loads(completed.stdout[completed.stdout.index("{") :])
    assert document["all_refused_as_expected"] is True
    codes = {row["observed_code"] for row in document["results"]}
    assert codes == {
        "PERMISSION_DENIED",
        "CONFIG_INVALID",
        "LOOKAHEAD_VIOLATION",
        "SCHEMA_VERSION_MISMATCH",
        "STALE_INPUT",
        "SOURCE_UNAVAILABLE",
        "INVALID_INPUT",
        "MISSING_CAPABILITY",
        "VERIFICATION_FAILED",
    }
    assert all(row["no_result_written"] for row in document["results"])


def test_the_evidence_report_is_complete_and_its_hash_is_stable(tmp_path, capsys):
    make_report = _load("scripts/make_report.py")
    config = tmp_path / "configs" / "demo.json"
    config.parent.mkdir()
    spec = json.loads((ROOT / "configs" / "demo.json").read_text())
    spec["backtest"]["end_date"] = "2023-12-29"
    spec["walk_forward"] = {
        "train_sessions": 80,
        "test_sessions": 40,
        "param_grid": {"lookback": [20, 40]},
    }
    config.write_text(json.dumps(spec))  # its dataset path is relative: generated on demand

    def build(out):
        assert make_report.main(["--config", str(config), "--out", str(out), "--skip-tests"]) == 0
        capsys.readouterr()
        return json.loads((out / "report.json").read_text())

    first, second = build(tmp_path / "one"), build(tmp_path / "two")

    assert first["ok"] is True and first["kind"] == "evidence_report"
    assert first["evidence_hash"] == second["evidence_hash"]
    assert first["evidence"] == second["evidence"]
    evidence = first["evidence"]
    assert evidence["verification"]["verified"] is True
    assert len(evidence["verification"]["checks"]) == 9
    assert [row["variant"] for row in evidence["cost_sensitivity"]] == [
        "as_configured",
        "no_slippage",
        "no_charges",
        "frictionless",
        "no_frictions_unlimited_liquidity",
    ]
    by_variant = {row["variant"]: row for row in evidence["cost_sensitivity"]}
    assert by_variant["no_charges"]["charges_e4"] == 0
    assert by_variant["no_slippage"]["slippage_e4"] == 0
    assert by_variant["frictionless"]["net_pnl_e4"] > by_variant["as_configured"]["net_pnl_e4"]
    assert evidence["walk_forward"]["aggregate"]["folds"] == 4
    assert {item["id"] for item in first["assumptions"]} >= {"A-CLOCK", "A-COSTS", "A-DELISTING"}
    assert first["not_verified"] and first["environment"]["python"]
    assert json.loads((tmp_path / "one" / "status.json").read_text())["state"] == "SUCCEEDED"
    markdown = (tmp_path / "one" / "report.md").read_text()
    for heading in (
        "## Demo backtest",
        "## Walk-forward evaluation",
        "## Assumptions",
        "## Not verified",
        "### What frictions cost",
    ):
        assert heading in markdown
