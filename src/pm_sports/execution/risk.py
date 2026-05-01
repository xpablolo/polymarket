"""Paper-execution risk checks."""

from __future__ import annotations

from dataclasses import dataclass

from pm_sports.schemas import OrderRequest, Position, Side


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_order_notional: float = 250.0
    max_position_notional: float = 1000.0
    max_total_exposure: float = float("inf")
    allow_short: bool = False


def validate_order(request: OrderRequest, price: float, cash: float, position: Position | None, limits: RiskLimits) -> None:
    if request.quantity <= 0:
        raise ValueError("quantity must be positive")
    notional = request.quantity * price
    if notional > limits.max_order_notional:
        raise ValueError("order exceeds max_order_notional")
    if request.side == Side.BUY and notional > cash:
        raise ValueError("insufficient cash")
    current_qty = position.quantity if position else 0.0
    if request.side == Side.SELL and not limits.allow_short and request.quantity > current_qty + 1e-12:
        raise ValueError("short selling disabled")
    projected_qty = current_qty + request.quantity if request.side == Side.BUY else current_qty - request.quantity
    if abs(projected_qty * price) > limits.max_position_notional:
        raise ValueError("position exceeds max_position_notional")
