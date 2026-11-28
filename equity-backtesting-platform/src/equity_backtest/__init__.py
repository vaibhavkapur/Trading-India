"""Indian cash-equity backtesting on point-in-time data. Simulation only.

Nothing in this package can reach a broker, an exchange or the network. Every figure it
produces comes from the dataset it was given, and the bundled datasets are synthetic.
"""

from ._version import FILL_MODEL_VERSION, SCHEMA_VERSION, __version__
from .errors import BacktestError, ErrorCode

__all__ = [
    "FILL_MODEL_VERSION",
    "SCHEMA_VERSION",
    "BacktestError",
    "ErrorCode",
    "__version__",
]
