"""Adapters: everything that touches files, Polars, DuckDB or another project's formats.

No adapter here reaches the network. A broker or vendor adapter would live in this
package, behind the same domain contracts, and would need its own mode, consent and
entitlement checks before the configuration layer agreed to load it.
"""
