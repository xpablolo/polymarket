"""Orderbook fill models for paper trading."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pm_sports.schemas import OrderBookSnapshot, PriceLevel, Side


class FillStatus(StrEnum):
    FILLED = "FILLED"
    PARTIAL = "PARTIAL"
    UNFILLED = "UNFILLED"


class FillReason(StrEnum):
    FILLED = "FILLED"
    PARTIAL_FILL_DEPTH_LIMIT = "PARTIAL_FILL_DEPTH_LIMIT"
    ZERO_DEPTH = "ZERO_DEPTH"
    FILL_NOT_POSSIBLE = "FILL_NOT_POSSIBLE"


@dataclass(frozen=True, slots=True)
class FillResult:
    requested_size: float
    filled_size: float
    avg_fill_price: float
    notional: float
    status: FillStatus
    reason: FillReason

    @property
    def unfilled_size(self) -> float:
        return max(self.requested_size - self.filled_size, 0.0)

    @property
    def is_filled(self) -> bool:
        return self.filled_size > 0

    @property
    def is_partial(self) -> bool:
        return self.status == FillStatus.PARTIAL

    # Backwards-compatible aliases used by existing broker/tests.
    @property
    def filled_quantity(self) -> float:
        return self.filled_size

    @property
    def average_price(self) -> float:
        return self.avg_fill_price


@dataclass(frozen=True, slots=True)
class TakerFillModel:
    """Conservative visible-depth taker fill model.

    BUY consumes asks from cheapest upward. SELL consumes bids from highest
    downward. Partial fills are allowed by default to preserve the previous
    behavior, but the returned `FillResult` now makes requested/unfilled size
    explicit for auditability.
    """

    allow_partial_fills: bool = True

    def simulate(
        self,
        snapshot: OrderBookSnapshot,
        side: Side,
        quantity: float,
        limit_price: float | None = None,
    ) -> FillResult:
        return taker_fill(
            snapshot,
            side,
            quantity,
            limit_price=limit_price,
            allow_partial_fills=self.allow_partial_fills,
        )


def taker_fill(
    snapshot: OrderBookSnapshot,
    side: Side,
    quantity: float,
    limit_price: float | None = None,
    *,
    allow_partial_fills: bool = True,
) -> FillResult:
    """Consume visible orderbook levels as a taker and return an auditable fill."""
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    levels = _sorted_levels(snapshot.asks if side == Side.BUY else snapshot.bids, side)
    visible_depth = sum(max(level.size, 0.0) for level in levels)
    if visible_depth <= 0:
        return FillResult(
            requested_size=quantity,
            filled_size=0.0,
            avg_fill_price=0.0,
            notional=0.0,
            status=FillStatus.UNFILLED,
            reason=FillReason.ZERO_DEPTH,
        )

    remaining = quantity
    notional = 0.0
    filled = 0.0
    for level in levels:
        if level.size <= 0:
            continue
        if side == Side.BUY and limit_price is not None and level.price > limit_price:
            break
        if side == Side.SELL and limit_price is not None and level.price < limit_price:
            break
        take = min(remaining, level.size)
        filled += take
        notional += take * level.price
        remaining -= take
        if remaining <= 1e-12:
            break

    if filled <= 0:
        return FillResult(
            requested_size=quantity,
            filled_size=0.0,
            avg_fill_price=0.0,
            notional=0.0,
            status=FillStatus.UNFILLED,
            reason=FillReason.FILL_NOT_POSSIBLE,
        )

    if filled + 1e-12 < quantity:
        if not allow_partial_fills:
            return FillResult(
                requested_size=quantity,
                filled_size=0.0,
                avg_fill_price=0.0,
                notional=0.0,
                status=FillStatus.UNFILLED,
                reason=FillReason.PARTIAL_FILL_DEPTH_LIMIT,
            )
        avg = notional / filled
        return FillResult(
            requested_size=quantity,
            filled_size=filled,
            avg_fill_price=avg,
            notional=notional,
            status=FillStatus.PARTIAL,
            reason=FillReason.PARTIAL_FILL_DEPTH_LIMIT,
        )

    avg = notional / filled
    return FillResult(
        requested_size=quantity,
        filled_size=filled,
        avg_fill_price=avg,
        notional=notional,
        status=FillStatus.FILLED,
        reason=FillReason.FILLED,
    )


def _sorted_levels(levels: list[PriceLevel], side: Side) -> list[PriceLevel]:
    return sorted(levels, key=lambda level: level.price, reverse=(side == Side.SELL))


__all__ = ["FillReason", "FillResult", "FillStatus", "TakerFillModel", "taker_fill"]
