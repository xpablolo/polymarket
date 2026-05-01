"""Robust mock-safe paper broker. It never sends orders to Polymarket."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

from pm_sports.execution.fees import fee_amount
from pm_sports.execution.fill_models import FillReason, FillStatus, taker_fill
from pm_sports.execution.risk import RiskLimits, validate_order
from pm_sports.schemas import OrderBookSnapshot, OrderRequest, PaperTrade, Position, Side


@dataclass(slots=True)
class PaperBroker:
    starting_cash: float = 10_000.0
    fee_rate: float = 0.0
    risk_limits: RiskLimits = field(default_factory=RiskLimits)
    allow_partial_fills: bool = True
    cash: float = field(init=False)
    positions: dict[str, Position] = field(default_factory=dict)
    trades: list[PaperTrade] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.starting_cash < 0:
            raise ValueError("starting_cash must be non-negative")
        self.cash = self.starting_cash

    def submit_order(self, request: OrderRequest, snapshot: OrderBookSnapshot) -> PaperTrade | None:
        fill = taker_fill(
            snapshot,
            request.side,
            request.quantity,
            request.limit_price,
            allow_partial_fills=self.allow_partial_fills,
        )
        if not fill.is_filled:
            if fill.reason == FillReason.PARTIAL_FILL_DEPTH_LIMIT:
                raise ValueError("partial fill depth limit")
            if fill.reason == FillReason.ZERO_DEPTH:
                raise ValueError("zero depth")
            return None

        position = self.positions.get(request.token_id)
        trade_fee = fee_amount(fill.notional, self.fee_rate)
        required_cash = fill.notional + trade_fee if request.side == Side.BUY else 0.0
        filled_request = OrderRequest(
            market_id=request.market_id,
            token_id=request.token_id,
            side=request.side,
            quantity=fill.filled_size,
            limit_price=request.limit_price,
            strategy=request.strategy,
            metadata=dict(request.metadata),
        )
        self._validate_total_exposure(filled_request, fill.average_price)
        validate_order(filled_request, fill.average_price, self.cash - trade_fee, position, self.risk_limits)
        if request.side == Side.BUY and required_cash > self.cash + 1e-12:
            raise ValueError("insufficient cash including fees")

        metadata = dict(request.metadata)
        metadata.update(
            {
                "requested_size": fill.requested_size,
                "filled_size": fill.filled_size,
                "unfilled_size": fill.unfilled_size,
                "fill_status": fill.status.value,
                "fill_reason": fill.reason.value,
                "requested_notional": _requested_notional(request, fill),
                "filled_notional": fill.notional,
                "unfilled_notional": max(_requested_notional(request, fill) - fill.notional, 0.0),
            }
        )
        trade = PaperTrade(
            order_id=str(uuid4()),
            market_id=request.market_id,
            token_id=request.token_id,
            side=request.side,
            quantity=fill.filled_quantity,
            price=fill.average_price,
            fee=trade_fee,
            strategy=request.strategy,
            metadata=metadata,
        )
        self._apply_trade(trade)
        self.trades.append(trade)
        if self.cash < -1e-9:
            raise RuntimeError("broker invariant violated: negative cash")
        return trade

    def _validate_total_exposure(self, request: OrderRequest, price: float) -> None:
        if self.risk_limits.max_total_exposure == float("inf"):
            return
        current_exposure = sum(abs(position.quantity * position.avg_price) for position in self.positions.values())
        projected_change = request.quantity * price if request.side == Side.BUY else 0.0
        if current_exposure + projected_change > self.risk_limits.max_total_exposure + 1e-12:
            raise ValueError("order exceeds max_total_exposure")

    def _apply_trade(self, trade: PaperTrade) -> None:
        position = self.positions.setdefault(trade.token_id, Position(market_id=trade.market_id, token_id=trade.token_id))
        if trade.side == Side.BUY:
            total_cost = position.avg_price * position.quantity + trade.price * trade.quantity
            position.quantity += trade.quantity
            position.avg_price = total_cost / position.quantity if position.quantity else 0.0
            self.cash -= trade.notional + trade.fee
            return
        # SELL reduces an existing long by default; short selling is blocked by risk.
        sell_qty = min(trade.quantity, position.quantity)
        position.realized_pnl += (trade.price - position.avg_price) * sell_qty - trade.fee
        position.quantity -= trade.quantity
        if abs(position.quantity) < 1e-12:
            position.quantity = 0.0
            position.avg_price = 0.0
        self.cash += trade.notional - trade.fee

    def equity(self, marks: dict[str, float] | None = None) -> float:
        marks = marks or {}
        value = self.cash
        for token_id, position in self.positions.items():
            value += position.quantity * marks.get(token_id, position.avg_price)
        return value


def _requested_notional(request: OrderRequest, fill) -> float:
    price = request.limit_price if request.limit_price is not None else fill.average_price
    return request.quantity * max(price, 0.0)


__all__ = ["PaperBroker"]
