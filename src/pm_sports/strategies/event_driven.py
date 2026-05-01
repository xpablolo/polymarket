"""Event-driven strategy skeleton for injuries/news/kickoff state changes."""

from __future__ import annotations

from dataclasses import dataclass

from pm_sports.schemas import Signal
from pm_sports.strategies.base import StrategyContext


@dataclass(slots=True)
class EventDrivenStrategy:
    name: str = "event_driven"

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        return []
