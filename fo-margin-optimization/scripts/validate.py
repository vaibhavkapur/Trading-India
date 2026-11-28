"""Compare the exported fixture report with an independently hand-calculated baseline."""

import json
import platform
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    report = json.loads((ROOT / "reports/demo.json").read_text())
    base, spread, reverse = (report[k] for k in ("baseline", "spread", "missing_ordered_preview"))
    # ₹1,250 worst move x 50 units, plus ₹50 per short unit.
    naked = (1250 + 50) * 50 * 100
    # ₹200 spread width, ₹45 long premium and ₹50 short add-on per unit.
    covered = (200 + 45 + 50) * 50 * 100
    comparisons = [
        ("naked_final", naked, base["quotes"][0]["required_paise"]),
        ("spread_final", covered, spread["quotes"][0]["required_paise"]),
        ("short_first_peak", naked, spread["quotes"][0]["peak_paise"]),
        ("long_first_peak", covered, reverse["quotes"][0]["peak_paise"]),
        ("ranked_spread", covered, base["scenarios"][0]["required_paise"]),
        ("preview_minus_model", 1250 * 100, spread["provider_minus_model_paise"]),
        (
            "reported_addon_difference",
            1250 * 100,
            spread["difference_components_paise"]["short_addon_paise"],
        ),
    ]
    error = max(abs(expected - actual) for _, expected, actual in comparisons)
    result = {
        "schema_version": "1.0",
        "workload": "one 50-unit short and both orderings of a 50-unit vertical",
        "seed": None,
        "generation": "fixed grid and fixed synthetic snapshots; no randomness",
        "environment": {
            "python": platform.python_version(),
            "os": platform.system(),
            "arch": platform.machine(),
        },
        "unit": "INR paise",
        "max_absolute_error_paise": error,
        "checks": [
            dict(metric=name, expected_paise=expected, observed_paise=actual)
            for name, expected, actual in comparisons
        ],
        "missing_preview_observed": reverse["quotes"][1]["required_paise"] is None,
        "live_broker_checks": "unverified",
        "model_validation": "numerical fixture agreement only",
    }
    (ROOT / "reports/validation.json").write_text(json.dumps(result, indent=2) + "\n")
    if error or not result["missing_preview_observed"]:
        raise SystemExit("fixture validation failed")
    print(
        f"{len(comparisons)} numerical checks passed with {error} paise maximum error. See reports/validation.json"
    )


if __name__ == "__main__":
    main()
