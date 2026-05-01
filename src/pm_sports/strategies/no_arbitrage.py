"""No-arbitrage scanner for complete outcome sets."""

from __future__ import annotations

from dataclasses import dataclass

from pm_sports.schemas import OrderBookSnapshot, Side, Signal
from pm_sports.strategies.base import StrategyContext


@dataclass(slots=True)
class NoArbitrageScanner:
    threshold: float = 0.0
    name: str = "no_arbitrage"

    def scan(self, books: list[OrderBookSnapshot]) -> dict[str, float] | None:
        best_asks = [book.best_ask for book in books]
        best_bids = [book.best_bid for book in books]
        if best_asks and all(price is not None for price in best_asks):
            ask_sum = sum(price for price in best_asks if price is not None)
            if ask_sum < 1.0 - self.threshold:
                return {"type": "buy_basket", "edge": round(1.0 - ask_sum, 10)}
        if best_bids and all(price is not None for price in best_bids):
            bid_sum = sum(price for price in best_bids if price is not None)
            if bid_sum > 1.0 + self.threshold:
                return {"type": "sell_basket", "edge": round(bid_sum - 1.0, 10)}
        return None

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        opportunity = self.scan(context.orderbooks)
        if not opportunity:
            return []
        side = Side.BUY if opportunity["type"] == "buy_basket" else Side.SELL
        signals: list[Signal] = []
        for book in context.orderbooks:
            price = book.best_ask if side == Side.BUY else book.best_bid
            if price is None:
                continue
            signals.append(
                Signal(
                    market_id=book.market_id,
                    token_id=book.token_id,
                    side=side,
                    fair_probability=1.0 / len(context.orderbooks),
                    market_price=price,
                    edge=opportunity["edge"],
                    size=1.0,
                    confidence=1.0,
                    reason=str(opportunity["type"]),
                    strategy=self.name,
                )
            )
        return signals
