#!/usr/bin/env python3
"""Collect public CLOB /book snapshots from stored markets. Read-only only."""

from __future__ import annotations

import argparse

import _bootstrap  # noqa: F401 - adds ./src for direct script execution
from pm_sports.cli import collect_orderbooks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market-limit", type=int, default=None)
    parser.add_argument("--limit", "--orderbook-limit", dest="orderbook_limit", type=int, default=None)
    parser.add_argument("--sports-only", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--football-only", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--min-liquidity", type=float, default=None)
    parser.add_argument("--min-volume-24h", type=float, default=None)
    args = parser.parse_args()
    print(
        collect_orderbooks(
            market_limit=args.market_limit,
            orderbook_limit=args.orderbook_limit,
            sports_only=args.sports_only,
            football_only=args.football_only,
            min_liquidity=args.min_liquidity,
            min_volume_24h=args.min_volume_24h,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
