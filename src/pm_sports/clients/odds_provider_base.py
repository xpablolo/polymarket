"""Read-only external odds provider abstractions.

Provider clients only fetch market data and normalize it into the existing
external odds CSV schema. They must not import or call any trading, broker,
wallet, order, paper, or backtest code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class OddsProviderError(RuntimeError):
    """Base error for read-only odds provider failures."""


class MissingOddsAPIKeyError(OddsProviderError):
    """Raised when a provider requires an API key and mock mode is disabled."""


class OddsProviderBase(ABC):
    """Small provider contract for read-only odds ingestion."""

    @abstractmethod
    def fetch_odds(self, **kwargs: Any) -> Any:
        """Fetch provider raw odds payload. Implementations are read-only."""

    @abstractmethod
    def normalize_odds(self, raw: Any) -> list[dict[str, Any]]:
        """Normalize provider raw payload into rows compatible with the CSV pipeline."""


__all__ = ["MissingOddsAPIKeyError", "OddsProviderBase", "OddsProviderError"]
