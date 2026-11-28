"""Offline secret and private-data scan of the project tree.

Runs every default ``detect-secrets`` plugin over each project file, plus
two checks specific to this repository:

* fixtures and examples may only contain the synthetic ``INE0SYN...`` ISINs,
* nothing may contain a PAN-shaped identifier.

Content hashes are expected in reports and lock files and would otherwise
trip the hex-entropy plugin; a hex finding is ignored only on a line that is
recognisably a sha256, a report id or a pinned git commit. Findings are
reported by file, line and type. The matched text is never printed.

Exit status is 0 when clean and 1 when anything is found.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from detect_secrets import SecretsCollection
from detect_secrets.settings import default_settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".venv",
    ".venv-audit",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "build",
    "dist",
}
SKIP_SUFFIXES = {".pyc", ".egg-info"}

_HASH_CONTEXT = re.compile(
    r"sha256|report_id|rr-[0-9a-f]{16}|git\+https://github\.com/\S+@[0-9a-f]{40}"
)
_ISIN = re.compile(r"\bIN[EF][0-9A-Z]{9}\b")
_SYNTHETIC_ISIN = re.compile(r"\bINE0SYN[A-Z]{2}[0-9]{3}\b")
_PAN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_SYNTHETIC_ONLY_DIRS = ("fixtures", "examples")


def project_files(root: Path) -> list[Path]:
    """Project files, excluding tool caches and any virtual environment.

    A directory holding ``pyvenv.cfg`` is a virtual environment whatever it is
    called, so third-party packages are never scanned as project content.
    """
    files = []
    for directory, subdirs, names in os.walk(root):
        here = Path(directory)
        subdirs[:] = sorted(
            name
            for name in subdirs
            if name not in SKIP_DIRS
            and not name.endswith(".egg-info")
            and not (here / name / "pyvenv.cfg").is_file()
        )
        files += [here / name for name in sorted(names) if Path(name).suffix not in SKIP_SUFFIXES]
    return files


def scan(root: Path) -> dict[str, Any]:
    files = project_files(root)
    findings: list[dict[str, Any]] = []
    ignored_hashes = 0

    for path in files:
        relative = path.relative_to(root).as_posix()
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            findings.append({"file": relative, "line": 0, "type": "Unreadable (not UTF-8) file"})
            continue

        collection = SecretsCollection()
        with default_settings():
            collection.scan_file(str(path))
        for _, secret in collection:
            line = lines[secret.line_number - 1] if 0 < secret.line_number <= len(lines) else ""
            if secret.type == "Hex High Entropy String" and _HASH_CONTEXT.search(line):
                ignored_hashes += 1
                continue
            findings.append({"file": relative, "line": secret.line_number, "type": secret.type})

        synthetic_only = relative.split("/", 1)[0] in _SYNTHETIC_ONLY_DIRS
        for number, line in enumerate(lines, start=1):
            if _PAN.search(line):
                findings.append({"file": relative, "line": number, "type": "PAN-shaped identifier"})
            if synthetic_only and any(
                not _SYNTHETIC_ISIN.fullmatch(match) for match in _ISIN.findall(line)
            ):
                findings.append({"file": relative, "line": number, "type": "Non-synthetic ISIN"})

    return {
        "tool": "detect-secrets (all default plugins) + repository checks",
        "files_scanned": len(files),
        "findings": findings,
        "content_hashes_ignored": ignored_hashes,
        "clean": not findings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()
    result = scan(PROJECT_ROOT)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for finding in result["findings"]:
            print(f"{finding['file']}:{finding['line']}: {finding['type']}")
        print(
            f"secret scan: {result['files_scanned']} files, {len(result['findings'])} finding(s), "
            f"{result['content_hashes_ignored']} content hash(es) ignored"
        )
    return 0 if result["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
