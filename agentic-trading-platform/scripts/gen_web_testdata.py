#!/usr/bin/env python3
"""Regenerate ``web/src/testdata/*.json`` and ``examples/*.json`` from a real policy gate.

    make build && .venv/bin/python scripts/gen_web_testdata.py

The approval console's unit tests run against the test-data files, so the
shapes they see are the shapes the services actually send. The two files in
``examples/`` are the worked example that ``examples/README.md`` explains.
Everything is synthetic fixture data. The one approval token is replaced by a
placeholder. ``tests/contract`` checks that the files still fit the Python
contracts and that the examples match the test data.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from atp_india.harness.world import World  # noqa: E402

OUT = ROOT / "web" / "src" / "testdata"
EXAMPLES = ROOT / "examples"
PLACEHOLDER_TOKEN = "apv1.apr_000001.synthetic-placeholder"  # noqa: S105 - not a credential


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    files: dict[str, Any] = {}
    # Fixed ids keep the generated files stable from run to run.
    counter = iter(range(1, 10_000))

    def new_id() -> str:
        return f"{next(counter):032x}"

    with World() as w:

        def ask(text: str, **selections: str | None) -> Any:
            from atp_india.domain.models import IntentRequest, Selections

            supersedes = selections.pop("supersedes", None)
            request = IntentRequest(
                text=text, selections=Selections.model_validate(selections), supersedes=supersedes
            )
            return w.agent(new_id=new_id).handle(request)

        files["health"] = w.owner.health()
        files["outcome-clarify-instrument"] = ask("Buy 10 shares of MERUBANK").model_dump(mode="json")
        files["outcome-clarify-product"] = ask(
            "Buy 10 shares of MERUBANK", instrument_key="NSE:MERUBANK"
        ).model_dump(mode="json")
        proposed = ask("Buy 10 shares of MERUBANK", instrument_key="NSE:MERUBANK", product="CNC")
        files["outcome-proposed"] = proposed.model_dump(mode="json")
        files["outcome-denied"] = ask("Buy 100 NSE:MERUBANK CNC").model_dump(mode="json")
        files["outcome-refused"] = ask("Buy 10 NSE:GANGAFIN CNC").model_dump(mode="json")
        files["outcome-no-action"] = ask("What is the price of NSE:MERUBANK?").model_dump(mode="json")
        files["outcome-hostile-name"] = ask("Buy 1 NSE:PROMPTINJ CNC").model_dump(mode="json")

        view = proposed.proposal
        if view is None:
            raise SystemExit("the clean request was not proposed")
        grant = w.owner.approve(view)
        token = grant.approval_token or ""
        approved = grant.model_dump(mode="json")
        approved["approval_token"] = PLACEHOLDER_TOKEN
        files["approval-granted"] = approved
        done = w.owner.execute(view.proposal_id, token, view.terms_hash)
        files["execution"] = done.model_dump(mode="json")
        files["proposal-executed"] = w.owner.proposal(view.proposal_id).model_dump(mode="json")
        files["reconstruct"] = w.owner.reconstruct(view.proposal_id)

    for name, data in files.items():
        text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        if token in text or token.split(".")[-1] in text:
            raise SystemExit(f"{name}: contains the real approval token")
        (OUT / f"{name}.json").write_text(text)
        print(f"wrote web/src/testdata/{name}.json")

    examples = {
        "buy-10-merubank": {
            "note": "Synthetic fixture data. The venue is simulated; no real order exists.",
            "request": {
                "text": "Buy 10 shares of MERUBANK",
                "selections": {"instrument_key": "NSE:MERUBANK", "product": "CNC"},
            },
            "agent_result": files["outcome-proposed"],
            "approval": files["approval-granted"],
            "execution": files["execution"],
        },
        "failure-over-limit": {
            "note": "Synthetic fixture data. The gate denies this order; nothing can be approved or sent.",
            "request": {"text": "Buy 100 NSE:MERUBANK CNC", "selections": {}},
            "agent_result": files["outcome-denied"],
        },
    }
    for name, data in examples.items():
        text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        if token in text or token.split(".")[-1] in text:
            raise SystemExit(f"{name}: contains the real approval token")
        (EXAMPLES / f"{name}.json").write_text(text)
        print(f"wrote examples/{name}.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
