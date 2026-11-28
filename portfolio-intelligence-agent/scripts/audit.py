"""Offline static security audit for Portfolio Intelligence Agent."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_IMPORTS = {"pickle", "marshal", "shelve", "telnetlib", "ftplib"}


def audit_file(path: Path) -> list[str]:
    issues: list[str] = []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FORBIDDEN_IMPORTS:
                    issues.append(f"{path}:{node.lineno}: forbidden import '{alias.name}'")
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.split(".")[0] in FORBIDDEN_IMPORTS:
                issues.append(f"{path}:{node.lineno}: forbidden import from '{node.module}'")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                issues.append(f"{path}:{node.lineno}: forbidden builtin call '{node.func.id}'")
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"system", "popen"}:
                issues.append(f"{path}:{node.lineno}: forbidden shell call '{node.func.attr}'")
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"post", "put", "delete"}
                and "live_guard.py" in str(path)
            ):
                issues.append(
                    f"{path}:{node.lineno}: mutating HTTP call '{node.func.attr}' in live_guard"
                )
    return issues


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    findings: list[str] = []
    for folder in (root / "src", root / "scripts"):
        for py_file in sorted(folder.rglob("*.py")):
            findings.extend(audit_file(py_file))

    if findings:
        for item in findings:
            print(f"SECURITY AUDIT FAIL: {item}", file=sys.stderr)
        return 1
    print("OK: Static security audit passed with 0 findings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
