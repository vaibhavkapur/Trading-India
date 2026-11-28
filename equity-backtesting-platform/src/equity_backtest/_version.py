"""Versions that take part in every run's identity.

``SCHEMA_VERSION`` covers the data contracts. ``FILL_MODEL_VERSION`` must be bumped
whenever a change could alter a fill, a charge or a ledger entry for the same inputs, so
that results produced under different rules never share a run id.
"""

__version__ = "0.1.0"
SCHEMA_VERSION = "1.0.0"
FILL_MODEL_VERSION = 1
