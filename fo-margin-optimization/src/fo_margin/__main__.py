import argparse
import json
import logging
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from .domain import Error
from .service import ROOT, Engine


def main():
    parser = argparse.ArgumentParser(description="Replay synthetic F&O margin previews")
    parser.add_argument("command", choices=["estimate", "demo", "report"])
    parser.add_argument("--request", type=Path, default=ROOT / "examples/request.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if os.environ.get("TRADING_MODE", "fixture") != "fixture":
            raise Error("UNSUPPORTED_CAPABILITY", "CLI requires fixture mode")
        engine = Engine()
        request = json.loads(args.request.read_text())
        result = engine.evaluate(request)
        if args.command != "estimate":
            spread = json.loads((ROOT / "examples/spread.json").read_text())
            reversed_spread = dict(spread, legs=list(reversed(spread["legs"])))
            result = {
                "schema_version": "1.0",
                "baseline": result,
                "spread": engine.evaluate(spread),
                "missing_ordered_preview": engine.evaluate(reversed_spread),
                "broker_account_verification": "unverified; mocked transport only",
            }
        if args.command == "demo" and not args.output:
            for label in ("baseline", "spread", "missing_ordered_preview"):
                case = result[label]
                model, preview = case["quotes"]
                print(f"{label}  [{case['status']}]")
                print(
                    f"  Modeled final {model['required_paise']:,} paise, modeled peak {model['peak_paise']:,} paise"
                )
                broker = preview["required_paise"]
                print(
                    f"  Synthetic preview {broker:,} paise"
                    if broker is not None
                    else f"  Preview unavailable ({preview['error_code']})"
                )
            print("Ranked alternatives for the baseline (lowest modeled final first)")
            for row in result["baseline"]["scenarios"]:
                leg = row["added_leg"]
                action = (
                    f"buy {leg['quantity']} {leg['instrument_id']}" if leg else "retain baseline"
                )
                print(f"  {action:<24} {row['required_paise']:>10,} paise")
            return 0
        output = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as temp:
                temp.write(output)
            os.replace(temp.name, args.output)
        else:
            sys.stdout.write(output)
    except (Error, ValueError, OSError) as exc:
        print(json.dumps({"error_code": getattr(exc, "code", "INVALID_INPUT")}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
