import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .contracts import Code, Problem, ScenarioRequest
from .fixtures import ROOT, load_snapshot
from .report import demo, export
from .service import analyze


def main():
    parser = argparse.ArgumentParser(description="Synthetic NIFTY option strategy research")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("demo")
    commands.add_parser("report").add_argument("--out", type=Path, default=ROOT / "reports")
    commands.add_parser("analyze").add_argument("request", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "report":
            export(args.out)
            print(args.out / "validation.json")
            return 0
        if args.action == "demo":
            data = demo()
        else:
            try:
                request = ScenarioRequest.model_validate_json(args.request.read_bytes())
            except ValidationError as exc:
                raise Problem(Code.INVALID, "Request does not match schema 1.0.") from exc
            data = analyze(request, load_snapshot()).model_dump(mode="json")
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    except (OSError, Problem) as exc:
        code, message = (
            (exc.code, str(exc)) if isinstance(exc, Problem) else (Code.SOURCE, "File unavailable.")
        )
        print(
            json.dumps({"schema_version": "1.0", "code": code, "message": message}), file=sys.stderr
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
