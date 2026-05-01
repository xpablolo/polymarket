#!/usr/bin/env python3
"""Collect public Gamma markets/events. Read-only, no auth, no trading."""

from __future__ import annotations

import argparse

import _bootstrap  # noqa: F401 - adds ./src for direct script execution
from pm_sports.cli import collect_markets


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", "--market-limit", dest="market_limit", type=int, default=None)
    parser.add_argument("--sports-only", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--football-only", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--min-liquidity", type=float, default=None)
    parser.add_argument("--min-volume-24h", type=float, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Do not fetch; only show what would happen.")
    args = parser.parse_args()
    print(
        collect_markets(
            live=not args.dry_run,
            market_limit=args.market_limit,
            sports_only=args.sports_only,
            football_only=args.football_only,
            min_liquidity=args.min_liquidity,
            min_volume_24h=args.min_volume_24h,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
