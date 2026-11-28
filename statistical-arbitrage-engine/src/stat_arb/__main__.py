"""CLI entrypoint for `python -m stat_arb`."""

from __future__ import annotations

import sys

from stat_arb.cli import main

if __name__ == "__main__":
    sys.exit(main())
