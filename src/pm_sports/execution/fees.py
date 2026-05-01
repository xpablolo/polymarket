"""Fee helpers for paper execution."""

from __future__ import annotations


def fee_amount(notional: float, rate: float = 0.0, *, minimum: float = 0.0, maximum: float | None = None) -> float:
    if notional < 0 or rate < 0:
        raise ValueError("notional and rate must be non-negative")
    fee = max(minimum, notional * rate) if notional > 0 else 0.0
    if maximum is not None:
        fee = min(fee, maximum)
    return fee
