"""External fair-value strategy using bookmaker odds as a research signal."""

from __future__ import annotations

from dataclasses import dataclass

from pm_sports.math.odds_math import devig_multiplicative, expected_value, kelly_fraction
from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, Side, Signal
from pm_sports.strategies.base import StrategyContext


@dataclass(slots=True)
class ExternalFairValueStrategy:
    edge_threshold: float = 0.02
    max_size: float = 10.0
    name: str = "external_fair_value"

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        fair_by_token = self._fair_probabilities(context.external_odds, context.orderbooks)
        signals: list[Signal] = []
        for book in context.orderbooks:
            fair = fair_by_token.get(book.token_id)
            if fair is None:
                continue
            if book.best_ask is not None:
                edge = expected_value(fair, book.best_ask, "BUY")
                if edge >= self.edge_threshold:
                    signals.append(self._signal(book, Side.BUY, fair, book.best_ask, edge, context.bankroll))
            if book.best_bid is not None:
                edge = expected_value(fair, book.best_bid, "SELL")
                if edge >= self.edge_threshold:
                    signals.append(self._signal(book, Side.SELL, fair, book.best_bid, edge, context.bankroll))
        return signals

    def _signal(self, book: OrderBookSnapshot, side: Side, fair: float, price: float, edge: float, bankroll: float) -> Signal:
        fraction = kelly_fraction(fair, price, fraction=0.1) if side == Side.BUY else 0.01
        size = min(self.max_size, max(1.0, bankroll * fraction / max(price, 0.01)))
        return Signal(
            market_id=book.market_id,
            token_id=book.token_id,
            side=side,
            fair_probability=fair,
            market_price=price,
            edge=edge,
            size=size,
            confidence=min(1.0, abs(edge) * 10),
            reason="external fair value edge",
            strategy=self.name,
        )

    def _fair_probabilities(self, odds: list[ExternalOddsSnapshot], books: list[OrderBookSnapshot]) -> dict[str, float]:
        if not odds:
            return {}
        # Minimal deterministic mapping: de-vig first odds snapshot by selection order to token order.
        fair_values = list(devig_multiplicative(odds[0].selections, odds_format=odds[0].odds_format).values())
        result: dict[str, float] = {}
        for idx, book in enumerate(books):
            if idx < len(fair_values):
                result[book.token_id] = fair_values[idx]
        return result
