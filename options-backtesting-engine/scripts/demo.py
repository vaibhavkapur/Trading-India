"""Show the successful spread and the missing-leg example from the exported report."""

import json
from pathlib import Path

report = json.loads(Path("build/report.json").read_text())
for name, index in [("spread", 0), ("spread", 2), ("stress", 2)]:
    t = report["trials"][name][index]
    print(
        f"{t['id']}  {t['entry']:7}  {t['filled_lots']}/{t['requested_lots']} lots  net {t['net_pnl']} paise  {[i['code'] for i in t['issues']]}"
    )
print("Held-out trials:", report["walk_forward"]["out_of_sample"]["scheduled"])
