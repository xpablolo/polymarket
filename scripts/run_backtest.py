#!/usr/bin/env python3
"""Convenience wrapper around ``pm_sports.cli.backtest``."""

from __future__ import annotations

import _bootstrap  # noqa: F401 - adds ./src for direct script execution
from pm_sports.cli import backtest


def main() -> int:
    print(backtest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
