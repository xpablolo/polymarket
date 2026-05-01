"""Market-making skeleton for research-only quote simulation."""

from __future__ import annotations

from dataclasses import dataclass

from pm_sports.schemas import Signal
from pm_sports.strategies.base import StrategyContext


@dataclass(slots=True)
class MarketMakingStrategy:
    name: str = "market_making"

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        # Real quote placement is intentionally out of scope. Future work can simulate maker fills only.
        return []
