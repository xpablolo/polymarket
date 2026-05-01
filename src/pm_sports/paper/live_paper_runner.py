"""Paper-only runner skeleton.

This module intentionally does not call authenticated trading endpoints. It wires
strategies to the existing paper broker for future scheduled/mock runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pm_sports.execution.paper_broker import PaperBroker
from pm_sports.schemas import OrderBookSnapshot, PaperTrade
from pm_sports.strategies.base import Strategy, StrategyContext


@dataclass(slots=True)
class LivePaperRunner:
    strategy: Strategy
    broker: PaperBroker = field(default_factory=PaperBroker)

    def run_once(self, orderbooks: list[OrderBookSnapshot], *, context: StrategyContext | None = None) -> list[PaperTrade]:
        ctx = context or StrategyContext(orderbooks=orderbooks, bankroll=self.broker.cash)
        before = len(self.broker.trades)
        for signal in self.strategy.generate_signals(ctx):
            # The full order-routing loop belongs in backtesting.engine today; this
            # runner stays conservative until live paper requirements are explicit.
            _ = signal
        return self.broker.trades[before:]


__all__ = ["LivePaperRunner"]
