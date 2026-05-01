"""Calibration-alpha skeleton for future model-vs-market residual research."""

from __future__ import annotations

from dataclasses import dataclass

from pm_sports.schemas import Signal
from pm_sports.strategies.base import StrategyContext


@dataclass(slots=True)
class CalibrationAlphaStrategy:
    name: str = "calibration_alpha"

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        return []
