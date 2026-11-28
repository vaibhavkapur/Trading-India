"""Repository-level contract: layout, commands, settings, docs in sync, offline by construction."""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from typing import Dict, List, Set

import pytest

from conftest import ROOT
from factor_engine import cli
from factor_engine.assumptions import render_markdown
from factor_engine.config import Settings
from factor_engine.errors import EXIT_CODES, ErrorCode

SRC = ROOT / "src" / "factor_engine"
REQUIRED_PATHS = [
    "README.md",
    "plan.md",
    "docs/architecture.md",
    "docs/runbook.md",
    "docs/assumptions.md",
    "docs/validation-report.md",
    "src/factor_engine/domain",
    "src/factor_engine/adapters",
    "src/factor_engine/services",
    "tests/unit",
    "tests/contract",
    "tests/integration",
    "tests/scenarios",
    "fixtures/synthetic_v1/manifest.json",
    "examples",
    "scripts/secret_scan.py",
    "config/baseline.toml",
    ".env.example",
    ".gitignore",
    "Makefile",
    "pyproject.toml",
    "requirements.lock",
    "requirements-runtime.lock",
]
REQUIRED_MAKE_TARGETS = ["setup", "lint", "test", "integration-test", "demo", "report"]
# Modules that open sockets, speak HTTP or start other programs. The engine is offline.
NETWORK_OR_PROCESS_MODULES = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "urllib3",
    "requests",
    "httpx",
    "aiohttp",
    "websocket",
    "websockets",
    "ftplib",
    "smtplib",
    "subprocess",
    "asyncio",
    "paramiko",
    "boto3",
}
# The services that implement the pipeline itself. They depend on ports, never on adapters.
# Wiring (pipeline), demo tampering (failure_scenarios) and file export (reporting) may.
CORE_SERVICES = [
    "market_data",
    "universe",
    "factors",
    "ranking",
    "portfolio",
    "signals",
    "simulation",
    "analytics",
    "walkforward",
]


def imported_modules(path: Path) -> Set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def source_files() -> List[Path]:
    return sorted(SRC.rglob("*.py"))


@pytest.mark.parametrize("relative", REQUIRED_PATHS)
def test_required_layout_exists(relative: str) -> None:
    assert (ROOT / relative).exists(), relative


def test_makefile_offers_the_required_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    targets = set(re.findall(r"^([a-z][a-z-]*):", makefile, flags=re.MULTILINE))
    assert set(REQUIRED_MAKE_TARGETS) <= targets
    assert "TRADING_MODE ?= fixture" in makefile  # fixture mode unless explicitly overridden
    phony = re.search(r"^\.PHONY:(.*?)(?:\n\n)", makefile, flags=re.MULTILINE | re.DOTALL)
    assert phony is not None
    assert set(REQUIRED_MAKE_TARGETS) <= set(phony.group(1).replace("\\", " ").split())


def test_env_example_lists_exactly_the_settings_the_engine_reads() -> None:
    declared: Dict[str, str] = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            name, _, value = line.partition("=")
            declared[name] = value
    read_by_engine = set(
        re.findall(r'environ\.get\(\s*"([A-Z_]+)"', (SRC / "config.py").read_text())
    )
    assert set(declared) == read_by_engine
    assert not re.search(
        r"os\.environ|getenv",
        "".join(
            path.read_text(encoding="utf-8")
            for path in source_files()
            if path.name not in ("cli.py", "config.py")
        ),
    )  # the environment is read in one place

    defaults = Settings()
    assert declared["TRADING_MODE"] == defaults.trading_mode == "fixture"
    assert declared["FACTOR_ENGINE_CONFIG"] == defaults.config_path
    assert declared["FACTOR_ENGINE_OUTPUT_DIR"] == defaults.output_dir
    assert declared["FACTOR_ENGINE_LOG_LEVEL"] == defaults.log_level
    assert declared["FACTOR_ENGINE_FIXTURES_DIR"] == ""
    # Names and defaults only: nothing that looks like a credential setting.
    for name in declared:
        assert not re.search(r"KEY|SECRET|TOKEN|PASSWORD|OTP|CLIENT|ACCOUNT", name), name
    assert Settings.from_env(declared) == defaults


def test_assumptions_document_is_generated_from_the_register() -> None:
    assert (ROOT / "docs" / "assumptions.md").read_text(encoding="utf-8") == render_markdown()


def test_every_error_code_has_its_own_exit_code() -> None:
    assert set(EXIT_CODES) == set(ErrorCode)
    codes = sorted(EXIT_CODES.values())
    assert len(set(codes)) == len(codes)
    reserved = {
        cli.EXIT_OK,
        cli.EXIT_UNEXPECTED,
        cli.EXIT_CHECK_FAILED,
        cli.EXIT_NO_STATUS,
        cli.EXIT_LAST_RUN_NOT_OK,
        cli.EXIT_CANCELLED,
    }
    assert not reserved & set(codes)
    # The categories the plan names are all present.
    for name in (
        "INVALID_INPUT",
        "MISSING_CAPABILITY",
        "STALE_INPUT",
        "PERMISSION_DENIED",
        "SOURCE_UNAVAILABLE",
    ):
        assert ErrorCode(name) in EXIT_CODES


def test_cli_exposes_the_documented_commands() -> None:
    assert set(cli.COMMANDS) == {
        "generate-fixtures",
        "health",
        "demo",
        "report",
        "status",
        "assumptions",
    }
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["place-order"])  # there is no such command, and there must not be
    assert excinfo.value.code == 2


def test_engine_imports_nothing_that_reaches_the_network_or_other_processes() -> None:
    offenders = {
        str(path.relative_to(ROOT)): sorted(
            name
            for name in imported_modules(path)
            if name.split(".")[0] in NETWORK_OR_PROCESS_MODULES
        )
        for path in source_files()
    }
    assert {path: names for path, names in offenders.items() if names} == {}


def test_dependency_direction_domain_then_services_then_adapters_at_the_edge() -> None:
    for path in sorted((SRC / "domain").glob("*.py")):
        for name in imported_modules(path):
            assert not name.startswith("factor_engine.adapters"), (path.name, name)
            assert not name.startswith("factor_engine.services"), (path.name, name)
    for path in sorted((SRC / "adapters").glob("*.py")):
        for name in imported_modules(path):
            assert not name.startswith("factor_engine.services"), (path.name, name)
    for module in CORE_SERVICES:
        for name in imported_modules(SRC / "services" / f"{module}.py"):
            assert not name.startswith("factor_engine.adapters"), (module, name)


def test_no_order_placement_or_credential_code_exists() -> None:
    pattern = re.compile(
        r"place_order|send_order|submit_order|modify_order|cancel_order|kiteconnect|smartapi"
        r"|totp|getpass|keyring|login\(",
        re.IGNORECASE,
    )
    for path in source_files():
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name


def test_lock_file_pins_every_runtime_and_development_dependency() -> None:
    def pins_of(filename: str) -> Dict[str, str]:
        pins: Dict[str, str] = {}
        for raw in (ROOT / filename).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("-r "):
                pins.update(pins_of(line[3:].strip()))
                continue
            assert "==" in line, f"unpinned requirement: {line}"
            name, _, version = line.partition("==")
            pins[name.strip().lower().replace("_", "-")] = version.strip()
        return pins

    runtime = pins_of("requirements-runtime.lock")
    everything = pins_of("requirements.lock")
    # The runtime file is exactly the declared runtime dependencies plus their closure.
    assert set(runtime) == {"polars", "polars-runtime-32", "duckdb", "numpy", "tomli"}
    assert set(runtime) <= set(everything)
    for required in ("pytest", "hypothesis", "ruff", "mypy", "pip-audit", "detect-secrets"):
        assert required in everything, required
        assert required not in runtime, required


def test_the_engine_imports_only_its_declared_runtime_dependencies() -> None:
    """Keeps the runtime lock honest: a new third-party import must be added to it."""
    declared = {"polars", "duckdb", "numpy", "tomli"}
    imported: Set[str] = set()
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])

    def installed_from_an_index(module: str) -> bool:
        if module == "tomllib":  # standard library from Python 3.11; tomli before that
            return False
        spec = importlib.util.find_spec(module)
        return spec is not None and "site-packages" in (spec.origin or "")

    assert "pyarrow" not in imported
    assert {m for m in imported if installed_from_an_index(m)} <= declared


def test_generated_and_local_files_are_ignored_by_git() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    for entry in (".venv/", "reports/", ".env"):
        assert entry in ignored, entry
    assert not (ROOT / ".env").exists()  # only the example is committed
