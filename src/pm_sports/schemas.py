"""Domain schemas used across data collection, research, and paper execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(slots=True)
class Market:
    id: str
    question: str
    slug: str | None = None
    event_slug: str | None = None
    outcomes: list[str] = field(default_factory=list)
    token_ids: list[str] = field(default_factory=list)
    active: bool = True
    closed: bool = False
    enable_order_book: bool = False
    sport: str | None = None
    league: str | None = None
    start_time: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_clob_tradeable_market_data(self) -> bool:
        """True when public CLOB orderbook data should exist for the market."""
        return bool(self.enable_order_book and self.token_ids)


@dataclass(frozen=True, slots=True)
class PriceLevel:
    price: float
    size: float


@dataclass(slots=True)
class OrderBookSnapshot:
    market_id: str
    token_id: str
    bids: list[PriceLevel] = field(default_factory=list)
    asks: list[PriceLevel] = field(default_factory=list)
    timestamp: datetime = field(default_factory=utc_now)
    tick_size: float | None = None
    min_order_size: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def best_bid(self) -> float | None:
        return max((level.price for level in self.bids), default=None)

    @property
    def best_ask(self) -> float | None:
        return min((level.price for level in self.asks), default=None)

    @property
    def midpoint(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2


@dataclass(slots=True)
class ExternalOddsSnapshot:
    event_id: str
    bookmaker: str
    sport: str
    market: str
    selections: dict[str, float]
    timestamp: datetime = field(default_factory=utc_now)
    odds_format: Literal["decimal", "american", "probability"] = "decimal"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Signal:
    market_id: str
    token_id: str
    side: Side
    fair_probability: float
    market_price: float
    edge: float
    size: float
    confidence: float
    reason: str
    strategy: str
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(slots=True)
class PaperTrade:
    order_id: str
    market_id: str
    token_id: str
    side: Side
    quantity: float
    price: float
    fee: float = 0.0
    strategy: str | None = None
    timestamp: datetime = field(default_factory=utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def notional(self) -> float:
        return self.quantity * self.price


@dataclass(slots=True)
class Position:
    market_id: str
    token_id: str
    quantity: float = 0.0
    avg_price: float = 0.0
    realized_pnl: float = 0.0

    def market_value(self, mark_price: float) -> float:
        return self.quantity * mark_price


@dataclass(slots=True)
class OrderRequest:
    market_id: str
    token_id: str
    side: Side
    quantity: float
    limit_price: float | None = None
    strategy: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
