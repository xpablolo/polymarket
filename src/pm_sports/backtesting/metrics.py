"""Backtest metrics."""

from __future__ import annotations

import statistics


def total_return(equity_curve: list[float]) -> float:
    if len(equity_curve) < 2 or equity_curve[0] == 0:
        return 0.0
    return equity_curve[-1] / equity_curve[0] - 1.0


def max_drawdown(equity_curve: list[float]) -> float:
    peak = float("-inf")
    worst = 0.0
    for equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            worst = min(worst, equity / peak - 1.0)
    return worst


def sharpe_like(equity_curve: list[float]) -> float:
    returns = [equity_curve[i] / equity_curve[i - 1] - 1.0 for i in range(1, len(equity_curve)) if equity_curve[i - 1] != 0]
    if len(returns) < 2:
        return 0.0
    stdev = statistics.pstdev(returns)
    return 0.0 if stdev < 1e-9 else statistics.mean(returns) / stdev
