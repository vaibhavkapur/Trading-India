"""Write the JSON Schema of every public contract to contracts/, or check that they are current.

    python scripts/export_contracts.py           # rewrite contracts/*.schema.json
    python scripts/export_contracts.py --check   # exit 1 if a contract changed without a new snapshot

A changed snapshot is a reviewable signal that a consumer-visible contract moved.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from research_agent.adapters.instrument_master import InstrumentMasterFixture  # noqa: E402
from research_agent.domain import models  # noqa: E402

CONTRACTS = {
    "brief_request": models.BriefRequest,
    "document": models.Document,
    "evidence": models.Evidence,
    "financial_fact": models.FinancialFact,
    "ingestion_report": models.IngestionReport,
    "instrument_master_fixture": InstrumentMasterFixture,
    "manifest": models.Manifest,
    "research_brief": models.ResearchBrief,
    "research_claim": models.ResearchClaim,
    "search_request": models.SearchRequest,
    "search_response": models.SearchResponse,
    "source_registry": models.SourceRegistry,
}


def rendered() -> dict[str, str]:
    return {
        f"{name}.schema.json": json.dumps(
            model.model_json_schema(mode="serialization"), indent=2, sort_keys=True
        )
        + "\n"
        for name, model in CONTRACTS.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    directory = ROOT / "contracts"
    files = rendered()
    if args.check:
        stale = [
            n
            for n, text in files.items()
            if not (directory / n).is_file() or (directory / n).read_text() != text
        ]
        extra = sorted(p.name for p in directory.glob("*.schema.json") if p.name not in files)
        if stale or extra:
            print(f"contract snapshots are out of date: changed={stale} unexpected={extra}", file=sys.stderr)
            return 1
        print(f"contract snapshots are up to date ({len(files)} schemas)")
        return 0
    directory.mkdir(exist_ok=True)
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    print(f"wrote {len(files)} schemas to contracts/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
