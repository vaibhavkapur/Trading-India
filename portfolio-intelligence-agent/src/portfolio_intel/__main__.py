"""Allow `python -m portfolio_intel` invocation."""

from portfolio_intel.services.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
