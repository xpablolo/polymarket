"""Universe-scale smart-wallet research helpers.

This package is intentionally diagnostic and read-only: it works with public
wallet-level flow data and local artifacts only. It contains no authentication,
private-key handling, signing, order placement/cancellation, broker integration,
paper/live trading, or copy-trading logic.
"""

from __future__ import annotations

from pm_sports.research.smart_wallets.universe.aggregation import (
    build_market_features,
    build_universe_outputs,
    build_wallet_features,
    dedupe_trades,
)
from pm_sports.research.smart_wallets.universe.strategy_inference import infer_wallet_strategy

__all__ = [
    "build_market_features",
    "build_universe_outputs",
    "build_wallet_features",
    "dedupe_trades",
    "infer_wallet_strategy",
]
