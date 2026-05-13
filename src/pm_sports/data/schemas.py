"""Canonical domain schemas re-exported at the requested data package path."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pm_sports.schemas import *  # noqa: F401,F403 - deliberate compatibility re-export


REQUIRED_EXTERNAL_ODDS_COLUMNS = {
    "timestamp",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "market_type",
    "bookmaker",
    "outcome",
    "decimal_odds",
}
EXTERNAL_ODDS_COLUMN_ALIASES = {
    "external_market_type": "market_type",
    "external_outcome": "outcome",
}
OPTIONAL_EXTERNAL_ODDS_COLUMNS = {
    "event_id_external",
    "source",
    "is_live",
    "period",
    "line",
    "handicap",
    "raw_json",
    "external_market_type",
    "external_market_subtype",
    "external_period",
    "external_supported_for_pm_matching",
    "external_outcome",
    "notes",
}
ACCEPTED_EXTERNAL_MARKET_TYPES = {
    "1x2",
    "two_way",
    "match_winner",
    "over_under",
    "to_advance",
    "tournament_winner",
    "next_goal",
}


@dataclass(slots=True)
class ExternalOddsCSVRow:
    timestamp: str
    event_name: str
    home_team: str
    away_team: str
    start_time: str
    sport: str
    league: str
    market_type: str
    bookmaker: str
    outcome: str
    decimal_odds: float
    event_id_external: str = ""
    source: str = ""
    is_live: bool = False
    period: str = ""
    line: str = ""
    handicap: str = ""
    raw_json: str = ""
    implied_prob_raw: float | None = None
    implied_prob_devigged: float | None = None
    overround: float | None = None
    valid_market_group: bool = False
    warning: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class WebSocketRawMessage:
    received_at: str
    url: str
    channel: str
    subscription_token_ids: list[str] = field(default_factory=list)
    raw_text: str = ""
    raw_json: Any | None = None
    parse_status: str = "raw"
    error: str = ""


@dataclass(slots=True)
class WebSocketOrderBookEvent:
    received_at: str
    event_type: str
    token_id: str = ""
    market_id: str = ""
    side: str = ""
    price: float | None = None
    size: float | None = None
    best_bid: float | None = None
    best_ask: float | None = None
    bid_size: float | None = None
    ask_size: float | None = None
    mid: float | None = None
    spread: float | None = None
    depth_top: float | None = None
    tick_size: float | None = None
    trade_price: float | None = None
    trade_size: float | None = None
    trade_side: str = ""
    level_removed: bool = False
    removal_reason: str = ""
    bids: list[dict[str, float]] = field(default_factory=list)
    asks: list[dict[str, float]] = field(default_factory=list)
    parse_status: str = "parsed"
    raw_json: Any | None = None


@dataclass(slots=True)
class BookState:
    token_id: str
    market_id: str = ""
    best_bid: float | None = None
    best_ask: float | None = None
    bid_size: float | None = None
    ask_size: float | None = None
    mid: float | None = None
    spread: float | None = None
    depth_top: float = 0.0
    tick_size: float | None = None
    last_trade_price: float | None = None
    last_trade_size: float | None = None
    last_event_type: str = ""
    first_seen_at: str = ""
    last_updated_at: str = ""
    update_count: int = 0
    snapshot_count: int = 0
    price_change_count: int = 0
    best_bid_ask_count: int = 0
    trade_count: int = 0
    unknown_count: int = 0
    removed_level_count: int = 0
    initial_best_bid: float | None = None
    initial_best_ask: float | None = None
    initial_depth_top: float | None = None
    initial_rest_best_bid: float | None = None
    initial_rest_best_ask: float | None = None
    initial_rest_depth_top: float | None = None
    initial_snapshot_status: str = ""
    drift_best_bid: float | None = None
    drift_best_ask: float | None = None
    status: str = "EMPTY"
    error: str = ""
