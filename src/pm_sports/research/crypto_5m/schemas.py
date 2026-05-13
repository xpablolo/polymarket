"""Schemas for BTC 5-minute Up/Down research observers.

Research-only: these objects model public market/price data and observer
signals. They deliberately contain no wallet, auth, signing, execution, broker,
order-placement, real-trading, or backtest surfaces. Paper rows in this package
are simulated diagnostics only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class BTC5MMarketWindow:
    event_slug: str
    market_slug: str
    condition_id: str
    start_ts: int | None
    end_ts: int | None
    question: str = ""
    title: str = ""
    up_token_id: str = ""
    down_token_id: str = ""
    raw_outcomes: list[Any] = field(default_factory=list)
    raw_clob_token_ids: list[Any] = field(default_factory=list)
    active: bool = False
    closed: bool = False
    source_url: str = ""
    source_type: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OrderBookLevel:
    price: float
    size: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class NormalizedOrderBook:
    token_id: str
    condition_id: str = ""
    timestamp: str = ""
    best_bid: float | None = None
    best_ask: float | None = None
    mid: float | None = None
    spread: float | None = None
    top_bid_size: float | None = None
    top_ask_size: float | None = None
    bids: list[OrderBookLevel] = field(default_factory=list)
    asks: list[OrderBookLevel] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["raw"] = self.raw
        return data


@dataclass(slots=True)
class MarketSnapshot:
    event_slug: str
    market_slug: str
    condition_id: str
    ts_ms: int
    up: NormalizedOrderBook
    down: NormalizedOrderBook
    synthetic_mid_sum: float | None = None
    synthetic_spread_sum: float | None = None
    chainlink_btc: float | None = None
    chainlink_ts_source: int | None = None
    chainlink_ts_recv: int | None = None
    binance_btc: float | None = None
    binance_ts_source: int | None = None
    binance_ts_recv: int | None = None
    price_to_beat: float | None = None
    price_to_beat_status: str = "unknown"
    btc_distance_bps: float | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PriceTick:
    source: str
    symbol: str
    timestamp_ms: int
    value: float
    received_ms: int | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PriceToBeatState:
    window_start_ms: int
    observer_started_ms: int
    k_price: float | None = None
    k_timestamp_ms: int | None = None
    missing_open_tick: bool = False
    frontend_price_to_beat: float | None = None
    frontend_diff: float | None = None
    current_price: float | None = None
    current_timestamp_ms: int | None = None
    btc_distance_bps: float | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class KCaptureDiagnostic:
    window_slug: str
    condition_id: str
    start_ts: int | None
    end_ts: int | None
    tracked_from_ms: int | None = None
    first_chainlink_tick_source_ts: int | None = None
    first_chainlink_tick_recv_ts: int | None = None
    last_chainlink_tick_source_ts: int | None = None
    last_chainlink_tick_recv_ts: int | None = None
    chainlink_ticks_seen: int = 0
    chainlink_parse_errors: int = 0
    price_to_beat: float | None = None
    k_source_ts_ms: int | None = None
    k_recv_ts_ms: int | None = None
    k_status: str = "not_tracked"
    valid_k: bool = False
    missing_open_tick: bool = False
    no_chainlink_ticks: bool = False
    parse_error: bool = False
    late_discovery: bool = False
    not_tracked: bool = True
    pending_next_window: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OverreactionSignal:
    signal_id: str
    event_slug: str
    market_slug: str
    condition_id: str
    signal_ts_ms: int
    seconds_from_start: float
    time_remaining_seconds: float
    favored_outcome: str
    favored_token_id: str
    favored_mid: float
    underdog_outcome: str
    underdog_token_id: str
    underdog_bid: float | None
    underdog_ask: float | None
    underdog_mid: float | None
    underdog_spread: float | None
    underdog_top_ask_size: float | None
    up_mid: float | None
    down_mid: float | None
    k_price: float | None = None
    btc_price: float | None = None
    btc_distance_bps: float | None = None
    reason: str = "early_overreaction"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SignalMarkout:
    signal_id: str
    market_slug: str
    underdog_outcome: str
    underdog_token_id: str
    signal_ts_ms: int
    signal_underdog_bid: float | None
    bid_after_5s: float | None = None
    bid_after_10s: float | None = None
    bid_after_30s: float | None = None
    bid_after_60s: float | None = None
    bid_after_120s: float | None = None
    max_bid_before_end: float | None = None
    max_bid_before_30s_to_end: float | None = None
    reached_30: bool = False
    reached_35: bool = False
    reached_40: bool = False
    reached_45: bool = False
    reached_50: bool = False
    recovered_05: bool = False
    recovered_10: bool = False
    worst_bid: float | None = None
    final_bid: float | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
