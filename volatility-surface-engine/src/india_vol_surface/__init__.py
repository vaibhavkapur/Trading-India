"""Indian Volatility Surface Engine.

Constructs transparent implied-volatility surfaces for Indian index options,
diagnoses static arbitrage violations, quantifies sparse-data uncertainty, and
exports interactive plots and numerical reproduction bundles.
"""

from india_vol_surface.domain.contracts import (
    SCHEMA_VERSION,
    ArbitrageDiagnostic,
    IVPoint,
    SurfaceFit,
    SurfaceInput,
)

__all__ = [
    "ArbitrageDiagnostic",
    "IVPoint",
    "SCHEMA_VERSION",
    "SurfaceFit",
    "SurfaceInput",
]
__version__ = "0.1.0"
