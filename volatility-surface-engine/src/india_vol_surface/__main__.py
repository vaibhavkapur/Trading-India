"""Module entrypoint for `python -m india_vol_surface`."""

from __future__ import annotations

import sys

from india_vol_surface.services.cli import main

if __name__ == "__main__":
    sys.exit(main())
