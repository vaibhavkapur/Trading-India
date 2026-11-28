"""The secret scanner must be able to fail.

Every sample below is assembled at run time from harmless pieces, so this
file itself contains nothing the scanner would report.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("secret_scan", ROOT / "scripts" / "secret_scan.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["secret_scan"] = module
    spec.loader.exec_module(module)
    return module


scan = _load()

RANDOM = "q7Zx2LmP" + "9vKt4BnW" + "8cYd3HsJ" + "6fRg5TuA"  # 32 mixed characters
HEX40 = "3f9a1c7e5b2d8064" + "af13c92e7b5d0684" + "1a2b3c4d"
NAME = "api_" + "key"
PASS = "pass" + "word"
SECRET = "sec" + "ret"
URL_SAMPLE = "postgres://admin:" + "hunter22" + "@db.internal:5432/app"

LEAKS = {
    "private-key-block": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "aws-access-key-id": "id = AKIA" + "IOSFODNN7EXAMPLQ",
    "github-token": "ghp_" + "a1B2c3D4e5F6" * 3,
    "slack-token": "xoxb-" + "123456789012-abcdefghij",
    "google-api-key": "AIza" + "SyA1b2C3d4E" * 3 + "f6",
    "llm-api-key": "sk-" + "proj1234567890abcdefghij",
    "json-web-token": "eyJ"
    + "hbGciOiJIUzI1NiJ9"
    + ".eyJ"
    + "zdWIiOiIxMjM0NTY3ODkwIn0"
    + ".dozjgNryP4J3jVmNHl0w5N",
    "credentials-in-url": URL_SAMPLE,
    "pan-like-identifier": "holder ABCDE" + "1234F verified",
    "credential-literal-not-marked-synthetic": f'{NAME} = "9d8f7a6b5c4e3d2f"',
    "bearer-literal-not-marked-synthetic": "Authorization: Bearer " + "abcDEF123456ghiJKL",
    "credential-in-url-query": "https://api.broker.invalid/v2/orders?access_" + "token=abc123def456ghi",
    "random-looking-string": f'value = "{RANDOM}"',
}


@pytest.mark.parametrize("rule", sorted(LEAKS))
def test_each_kind_of_leak_is_reported(rule: str) -> None:
    findings = scan.scan_text("sample.txt", f"first line\n{LEAKS[rule]}\nlast line\n")
    assert rule in {f.rule for f in findings}, findings
    assert all(f.line == 2 for f in findings)


@pytest.mark.parametrize(
    "line",
    [
        f'{PASS}: "S3cure-Pa55-2026"',
        f"{PASS} = 'correct-horse-battery'",
        f'"client_{SECRET}": "0123456789abcdef"',
        f"const {NAME} = `live-key-0123456789`",
        f'{SECRET} := "prod-signing-key-01"',
        f'GATE_APPROVER_{SECRET.upper()}="owner-credential-01"',
        f"hex = {HEX40}",
    ],
)
def test_unmarked_credential_literals_in_several_syntaxes_are_reported(line: str) -> None:
    assert scan.scan_text("sample.txt", line), line


@pytest.mark.parametrize(
    "line",
    [
        'AGENT_TOKEN = "fixture-agent-token"',
        'DevApprovalSecret = "dev-only-approval-secret"',
        '"GATE_AGENT_TOKEN": "test-agent-token-0001"',
        'api_key = "${ATP_LLM_API_KEY}"',
        'token = "<paste your own token here>"',
        'curl -H "Authorization: Bearer $ATP_API_TOKEN" http://127.0.0.1:8000/v1/tools',
        'curl -H "Authorization: Bearer dev-api-token" http://127.0.0.1:8000/v1/tools',
        '"terms_hash": "sha256:' + "ab12" * 16 + '"',
        '"head_hash": "' + "cd34" * 16 + '"',
        "GENESIS = " + "0" * 64,
        "see https://github.com/example/repo/tree/" + HEX40 + "/docs/long-path-name-for-a-document",
        "def test_every_term_that_decides_what_executes_changes_the_hash() -> None:",
        "func TestApprovalIsBoundToTheExactTermsHashAndProposal2026(t *testing.T) {",
        "password must be at least 12 characters",
        'token = "short"',
        "symbol MERUBANK26DECFUT isin INE0SYN01018",
    ],
)
def test_placeholders_digests_and_ordinary_code_are_not_reported(line: str) -> None:
    assert scan.scan_text("sample.txt", line) == [], line


def test_a_pragma_exempts_one_line_only() -> None:
    leak = LEAKS["credential-literal-not-marked-synthetic"]
    text = f"{leak}  # pragma: allowlist secret\n{leak}\n"
    assert [f.line for f in scan.scan_text("sample.txt", text)] == [2]


def test_findings_never_contain_the_value() -> None:
    for rule, sample in LEAKS.items():
        for finding in scan.scan_text("sample.txt", sample):
            assert len(finding.excerpt) < 24, rule
            assert RANDOM not in finding.excerpt
            assert finding.excerpt not in sample or len(finding.excerpt) <= 4, rule


def test_env_files_and_key_files(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / ".env").write_text("GATE_APPROVER_TOKEN=whatever\n")
    (tmp_path / "server.pem").write_text("x")
    (tmp_path / "src" / "id_ed25519").write_text("x")
    (tmp_path / ".env.example").write_text(
        "TRADING_MODE=fixture\nATP_API_TOKEN=\nGATE_AGENT_TOKEN=dev-agent-token\nATP_LLM_API_KEY=\n"
    )
    findings, scanned = scan.scan_tree(tmp_path)
    assert sorted((f.path, f.rule) for f in findings) == [
        (".env", "file-should-not-be-committed"),
        ("server.pem", "file-should-not-be-committed"),
        ("src/id_ed25519", "file-should-not-be-committed"),
    ]
    assert scanned == 1

    (tmp_path / ".env.example").write_text("ATP_LLM_API_KEY=Zx81kd92mfKQ\n")
    findings, _ = scan.scan_tree(tmp_path)
    assert (".env.example", "credential-in-env-file") in {(f.path, f.rule) for f in findings}


def test_skipped_directories_and_lock_files_are_not_read(tmp_path: Path) -> None:
    leak = LEAKS["private-key-block"]
    for skipped in (".venv/lib", "node_modules/pkg", ".tooling/uv", "data/gate", "bin"):
        (tmp_path / skipped).mkdir(parents=True)
        (tmp_path / skipped / "file.txt").write_text(leak)
    (tmp_path / "uv.lock").write_text(leak)
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "validation-report.json").write_text(json.dumps({"note": leak}))
    findings, scanned = scan.scan_tree(tmp_path)
    assert [(f.path, f.rule) for f in findings] == [("reports/validation-report.json", "private-key-block")]
    assert scanned == 1  # reports are scanned: a generated report must be as clean as the source


def test_exit_status_and_json_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "clean.py").write_text("x = 1\n")
    out = tmp_path / "out" / "scan.json"
    assert scan.main([str(tmp_path), "--json", str(out)]) == 0
    assert json.loads(out.read_text())["findings"] == []

    (tmp_path / "leak.py").write_text(LEAKS["github-token"] + "\n")
    assert scan.main([str(tmp_path), "--json", str(out)]) == 1
    report = json.loads(out.read_text())
    assert [(f["path"], f["line"], f["rule"]) for f in report["findings"]] == [("leak.py", 1, "github-token")]
    assert "a1B2c3D4e5F6" not in out.read_text()
    assert "leak.py:1: github-token" in capsys.readouterr().out
    assert scan.main([str(tmp_path / "missing")]) == 2


def test_this_repository_is_clean() -> None:
    findings, scanned = scan.scan_tree(ROOT)
    assert findings == []
    assert scanned > 50
