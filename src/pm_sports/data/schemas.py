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
