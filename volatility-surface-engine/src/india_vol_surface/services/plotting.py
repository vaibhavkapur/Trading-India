"""M5: Interactive Plotly visualizations for 3D IV surfaces, smiles, uncertainty, and arbitrage."""

from __future__ import annotations

import math
from typing import Any, Dict, List

import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from india_vol_surface.domain.contracts import SurfaceBuildResult
from india_vol_surface.domain.smile_fit import evaluate_smile_iv
from india_vol_surface.domain.surface import VolatilitySurfaceModel


def build_surface_3d_figure(result: SurfaceBuildResult) -> go.Figure:
    """Create a 3D implied-volatility surface figure with market points and arbitrage markers."""
    model = VolatilitySurfaceModel(result)
    k_grid, t_grid, iv_mat = model.sample_common_grid(k_points=31, t_points=15)

    fig = go.Figure()
    fig.add_trace(
        go.Surface(
            x=k_grid.tolist(),
            y=(t_grid * 365.0).tolist(),
            z=(iv_mat * 100.0).tolist(),
            colorscale="Viridis",
            opacity=0.88,
            name="Calibrated IV Surface (%)",
            colorbar={"title": "IV (%)"},
        )
    )

    obs_k: List[float] = []
    obs_dte: List[float] = []
    obs_iv: List[float] = []
    obs_text: List[str] = []
    for fit in result.fits:
        dte = fit.time_to_expiry_years * 365.0
        for pt in fit.iv_points:
            obs_k.append(pt.log_moneyness)
            obs_dte.append(dte)
            obs_iv.append(pt.implied_vol * 100.0)
            obs_text.append(
                f"{fit.expiry_date.isoformat()} | K={pt.strike} {pt.right.value} | "
                f"IV={pt.implied_vol * 100:.2f}% | Mid={pt.mid} INR"
            )

    fig.add_trace(
        go.Scatter3d(
            x=obs_k,
            y=obs_dte,
            z=obs_iv,
            mode="markers",
            marker={"size": 4, "color": "#111827"},
            text=obs_text,
            hoverinfo="text",
            name="Market IV Quotes",
        )
    )

    violations = [d for d in result.arbitrage_diagnostics if d.severity == "violation"]
    if violations:
        v_k: List[float] = []
        v_dte: List[float] = []
        v_iv: List[float] = []
        v_text: List[str] = []
        for diag in violations:
            try:
                q = model.query(
                    expiry_years=diag.time_to_expiry_years,
                    log_moneyness=diag.log_moneyness,
                    allow_extrapolation=True,
                )
                z_val = q.implied_vol * 100.0
            except Exception:
                z_val = float(np.mean(iv_mat) * 100.0)
            v_k.append(diag.log_moneyness)
            v_dte.append(diag.time_to_expiry_years * 365.0)
            v_iv.append(z_val)
            v_text.append(f"[{diag.kind.value}] {diag.detail}")

        fig.add_trace(
            go.Scatter3d(
                x=v_k,
                y=v_dte,
                z=v_iv,
                mode="markers",
                marker={"size": 7, "color": "#dc2626", "symbol": "diamond"},
                text=v_text,
                hoverinfo="text",
                name="Arbitrage Violations",
            )
        )

    status = "ARBITRAGE-FREE" if result.is_arbitrage_free else "ARBITRAGE VIOLATIONS DETECTED"
    fig.update_layout(
        title=f"{result.underlying} Implied Volatility Surface ({result.surface_id}) — {status}",
        scene={
            "xaxis_title": "Log-Moneyness ln(K/F)",
            "yaxis_title": "Days to Expiry (ACT/365F)",
            "zaxis_title": "Implied Volatility (%)",
        },
        margin={"l": 20, "r": 20, "t": 60, "b": 20},
    )
    return fig


def build_smiles_figure(result: SurfaceBuildResult) -> go.Figure:
    """Create per-expiry 2D smile subplots showing fitted curve, bid-ask IV, uncertainty, and flags."""
    n = len(result.fits)
    titles = []
    for fit in result.fits:
        sparse_tag = " [SPARSE]" if fit.is_sparse else ""
        titles.append(
            f"{fit.expiry_date.isoformat()} ({fit.time_to_expiry_years * 365:.1f}d, "
            f"{fit.model.value.upper()}){sparse_tag}"
        )

    fig = make_subplots(
        rows=n, cols=1, subplot_titles=titles, vertical_spacing=0.12 if n > 1 else 0.05
    )

    for row_idx, fit in enumerate(result.fits, start=1):
        k_dense = np.linspace(fit.k_min, fit.k_max, 81)
        iv_dense = evaluate_smile_iv(k_dense, fit) * 100.0
        strikes_dense = float(fit.forward) * np.exp(k_dense)

        fig.add_trace(
            go.Scatter(
                x=strikes_dense.tolist(),
                y=iv_dense.tolist(),
                mode="lines",
                name=f"Fit {fit.expiry_date.isoformat()}",
                line={"color": "#2563eb", "width": 2},
            ),
            row=row_idx,
            col=1,
        )

        # Uncertainty band if bootstrap CI available
        hw = fit.uncertainty.bootstrap_iv_ci95_halfwidth_max
        if hw is not None and math.isfinite(hw):
            upper = (iv_dense + hw * 100.0).tolist()
            lower = np.maximum(iv_dense - hw * 100.0, 0.0).tolist()
            fig.add_trace(
                go.Scatter(
                    x=strikes_dense.tolist() + strikes_dense.tolist()[::-1],
                    y=upper + lower[::-1],
                    fill="toself",
                    fillcolor="rgba(37, 99, 235, 0.14)",
                    line={"color": "rgba(255,255,255,0)"},
                    hoverinfo="skip",
                    name=f"95% Uncertainty ({fit.expiry_date.isoformat()})",
                ),
                row=row_idx,
                col=1,
            )

        obs_k = [float(p.strike) for p in fit.iv_points]
        obs_iv = [p.implied_vol * 100.0 for p in fit.iv_points]
        err_iv = [0.5 * p.iv_spread * 100.0 for p in fit.iv_points]
        fig.add_trace(
            go.Scatter(
                x=obs_k,
                y=obs_iv,
                mode="markers",
                error_y={"type": "data", "array": err_iv, "visible": True},
                marker={"color": "#111827", "size": 6},
                name=f"Market IV {fit.expiry_date.isoformat()}",
            ),
            row=row_idx,
            col=1,
        )

        # Overlay arbitrage diagnostics for this expiry
        exp_viols = [
            d
            for d in result.arbitrage_diagnostics
            if d.severity == "violation"
            and d.expiry_date == fit.expiry_date
            and d.strike is not None
        ]
        if exp_viols:
            vk = [float(d.strike) for d in exp_viols if d.strike is not None]
            viv = [
                float(evaluate_smile_iv(np.array([d.log_moneyness]), fit)[0]) * 100.0
                for d in exp_viols
            ]
            fig.add_trace(
                go.Scatter(
                    x=vk,
                    y=viv,
                    mode="markers",
                    marker={"color": "#dc2626", "size": 10, "symbol": "x"},
                    text=[d.detail for d in exp_viols],
                    hoverinfo="text",
                    name=f"Arbitrage {fit.expiry_date.isoformat()}",
                ),
                row=row_idx,
                col=1,
            )

        fig.update_xaxes(title_text="Strike (INR)", row=row_idx, col=1)
        fig.update_yaxes(title_text="IV (%)", row=row_idx, col=1)

    fig.update_layout(
        title=f"{result.underlying} Per-Expiry Volatility Smiles ({result.surface_id})",
        height=max(380, 320 * n),
        showlegend=True,
    )
    return fig


def build_plot_payload(result: SurfaceBuildResult) -> Dict[str, Any]:
    """Return both JSON figure dicts and HTML strings for API & bundle export."""
    fig_3d = build_surface_3d_figure(result)
    fig_smiles = build_smiles_figure(result)
    return {
        "surface_id": result.surface_id,
        "surface_3d_spec": fig_3d.to_plotly_json(),
        "smiles_2d_spec": fig_smiles.to_plotly_json(),
        "surface_3d_html": fig_3d.to_html(full_html=True, include_plotlyjs="cdn"),
        "smiles_2d_html": fig_smiles.to_html(full_html=True, include_plotlyjs="cdn"),
    }
