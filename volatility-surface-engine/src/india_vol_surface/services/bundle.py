"""M5: Numerical reproduction bundle exporter (JSON data, assumptions, plots, and content hashes)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict

from india_vol_surface.domain.contracts import SCHEMA_VERSION, SurfaceBuildResult
from india_vol_surface.services.plotting import build_plot_payload


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def export_reproduction_bundle(
    result: SurfaceBuildResult,
    output_dir: Path,
    *,
    prefix: str = "surface",
) -> Dict[str, Any]:
    """Write a complete, deterministic numerical reproduction bundle to output_dir.

    Artifacts written:
      - `<prefix>_bundle.json`: full SurfaceBuildResult + assumptions + runtime metadata + SHA-256
      - `<prefix>_3d.html`: interactive Plotly 3D surface plot
      - `<prefix>_smiles.html`: interactive Plotly per-expiry smiles with uncertainty & arbitrage markers
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    surface_payload = result.model_dump(mode="json")
    canonical_json = json.dumps(surface_payload, indent=2, sort_keys=True)
    payload_sha256 = _sha256_text(canonical_json)

    plots = build_plot_payload(result)
    html_3d_path = out / f"{prefix}_3d.html"
    html_smiles_path = out / f"{prefix}_smiles.html"
    html_3d_path.write_text(str(plots["surface_3d_html"]), encoding="utf-8")
    html_smiles_path.write_text(str(plots["smiles_2d_html"]), encoding="utf-8")

    bundle: Dict[str, Any] = {
        "bundle_schema_version": SCHEMA_VERSION,
        "surface_id": result.surface_id,
        "snapshot_id": result.snapshot_id,
        "payload_sha256": payload_sha256,
        "summary": {
            "underlying": result.underlying,
            "as_of_utc": result.as_of.isoformat().replace("+00:00", "Z"),
            "as_of_ist": result.as_of_ist,
            "execution_mode": result.execution_mode,
            "expiry_count": len(result.fits),
            "accepted_quotes": result.accepted_quotes,
            "rejected_quotes": result.rejected_quotes,
            "overall_weighted_rmse_iv": result.overall_weighted_rmse_iv,
            "is_arbitrage_free": result.is_arbitrage_free,
            "arbitrage_violation_count": sum(
                1 for d in result.arbitrage_diagnostics if d.severity == "violation"
            ),
            "has_sparse_expiries": result.has_sparse_expiries,
            "sparse_expiries": [
                sd.expiry_date.isoformat() for sd in result.sparse_diagnostics if sd.is_sparse
            ],
        },
        "artifacts": {
            "surface_3d_html": html_3d_path.name,
            "smiles_2d_html": html_smiles_path.name,
            "surface_3d_sha256": _sha256_text(str(plots["surface_3d_html"])),
            "smiles_2d_sha256": _sha256_text(str(plots["smiles_2d_html"])),
        },
        "surface": surface_payload,
    }

    bundle_path = out / f"{prefix}_bundle.json"
    bundle_path.write_text(json.dumps(bundle, indent=2, sort_keys=True), encoding="utf-8")

    return {
        "bundle_path": str(bundle_path),
        "surface_3d_html_path": str(html_3d_path),
        "smiles_2d_html_path": str(html_smiles_path),
        "payload_sha256": payload_sha256,
        "surface_id": result.surface_id,
    }
