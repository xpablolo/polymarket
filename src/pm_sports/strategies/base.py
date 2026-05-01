"""Strategy base classes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, Signal


@dataclass(slots=True)
class StrategyContext:
    orderbooks: list[OrderBookSnapshot] = field(default_factory=list)
    external_odds: list[ExternalOddsSnapshot] = field(default_factory=list)
    bankroll: float = 10_000.0


class Strategy(Protocol):
    name: str

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        ...
