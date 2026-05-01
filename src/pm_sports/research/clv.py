"""Closing-line value helpers."""

from __future__ import annotations


def closing_line_value(entry_price: float, closing_price: float, side: str = "BUY") -> float:
    if side.upper() == "BUY":
        return closing_price - entry_price
    if side.upper() == "SELL":
        return entry_price - closing_price
    raise ValueError("side must be BUY or SELL")


__all__ = ["closing_line_value"]
