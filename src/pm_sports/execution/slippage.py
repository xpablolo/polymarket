"""Simple slippage models."""

from __future__ import annotations

from pm_sports.schemas import Side


def bps_slippage(price: float, side: Side, bps: float = 0.0) -> float:
    if price <= 0 or bps < 0:
        raise ValueError("price must be positive and bps non-negative")
    multiplier = 1.0 + bps / 10_000.0 if side == Side.BUY else 1.0 - bps / 10_000.0
    return min(max(price * multiplier, 0.0001), 0.9999)
