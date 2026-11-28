"""Offline AST static security & dependency hygiene scanner for src/ and scripts/."""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]

BANNED_CALLS = {"eval", "exec", "compile", "__import__"}
BANNED_MODULES_IN_DOMAIN = {
    "urllib",
    "urllib.request",
    "http.client",
    "socket",
    "httpx",
    "requests",
}
BANNED_ATTR_CALLS = {
    ("pickle", "load"),
    ("pickle", "loads"),
    ("yaml", "load"),
    ("os", "system"),
}


def scan_python_file(path: Path, root: Path) -> list[dict[str, Any]]:
    rel = path.relative_to(root).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    findings: list[dict[str, Any]] = []
    in_domain = "/domain/" in rel

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and in_domain:
            names = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else ([node.module] if node.module else [])
            )
            for mod in names:
                if mod and mod.split(".")[0] in BANNED_MODULES_IN_DOMAIN:
                    findings.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "rule": "DOMAIN_NO_NETWORK",
                            "message": f"Network/HTTP module '{mod}' imported in core domain.",
                        }
                    )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
                findings.append(
                    {
                        "file": rel,
                        "line": node.lineno,
                        "rule": "BANNED_DYNAMIC_EXEC",
                        "message": f"Use of '{node.func.id}' is prohibited.",
                    }
                )
            elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                pair = (node.func.value.id, node.func.attr)
                if pair in BANNED_ATTR_CALLS:
                    findings.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "rule": "UNSAFE_CALL",
                            "message": f"Unsafe call '{pair[0]}.{pair[1]}' detected.",
                        }
                    )
                if pair[0] == "subprocess":
                    for kw in node.keywords:
                        if (
                            kw.arg == "shell"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value is True
                        ):
                            findings.append(
                                {
                                    "file": rel,
                                    "line": node.lineno,
                                    "rule": "SUBPROCESS_SHELL_TRUE",
                                    "message": "subprocess with shell=True is prohibited.",
                                }
                            )
    return findings


def check_pinned_lockfile(root: Path) -> list[dict[str, Any]]:
    lock = root / "requirements.lock"
    if not lock.is_file():
        return [
            {
                "file": "requirements.lock",
                "line": 0,
                "rule": "MISSING_LOCKFILE",
                "message": "Missing pinned requirements.lock",
            }
        ]
    findings: list[dict[str, Any]] = []
    for lineno, raw in enumerate(lock.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "==" not in line:
            findings.append(
                {
                    "file": "requirements.lock",
                    "line": lineno,
                    "rule": "UNPINNED_DEPENDENCY",
                    "message": f"Dependency line is not exact-pinned with '==': {line}",
                }
            )
    return findings


def scan(root: Path) -> dict[str, Any]:
    targets: list[Path] = []
    for folder in ("src", "scripts"):
        base = root / folder
        if base.is_dir():
            targets.extend(sorted(base.rglob("*.py")))
    findings: list[dict[str, Any]] = []
    for path in targets:
        findings.extend(scan_python_file(path, root))
    findings.extend(check_pinned_lockfile(root))
    return {
        "tool": "offline_ast_security_and_dependency_scan",
        "files_scanned": len(targets),
        "findings": findings,
        "clean": len(findings) == 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = scan(PROJECT_ROOT)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for item in result["findings"]:
            print(f"{item['file']}:{item['line']} [{item['rule']}]: {item['message']}")
        print(
            f"security_scan: {result['files_scanned']} python files scanned, "
            f"{len(result['findings'])} finding(s)"
        )
    return 0 if result["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
