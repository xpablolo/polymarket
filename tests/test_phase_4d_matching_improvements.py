from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from pm_sports.config import load_effective_config
from pm_sports.data.football_market_parsing import parse_pm_line
from pm_sports.research.football_matching import (
    filter_pm_markets_for_provider_matching,
    load_team_aliases,
    match_polymarket_to_external,
    normalize_team_name,
    over_under_line_detail,
    resolve_pm_event_time,
)


def market(**overrides):
    row = {
        "market_id": "m1",
        "question": "Will Arsenal FC win on 2026-05-02?",
        "slug": "arsenal-win",
        "event_slug": "arsenal-fulham",
        "sport": "football",
        "market_type": "match_winner",
        "start_time": "2026-05-02T16:30:00Z",
        "end_time": "2026-05-02T16:30:00Z",
        "outcomes": ["Yes", "No"],
        "clobTokenIds": ["yes", "no"],
        "enable_order_book": True,
        "closed": False,
        "raw_json": {
            "event": {"startTime": "2026-05-02T16:30:00Z", "endDate": "2026-05-02T16:30:00Z"},
            "market": {"gameStartTime": "2026-05-02 16:30:00+00", "endDate": "2026-05-02T16:30:00Z"},
        },
    }
    row.update(overrides)
    return row


def book(**overrides):
    row = {"market_id": "m1", "has_bid": True, "has_ask": True, "best_bid": 0.5, "best_ask": 0.51}
    row.update(overrides)
    return row


def odds_group(line="2.5"):
    return {"market_type": "over_under", "line": line, "rows": [{"outcome": "Over"}, {"outcome": "Under"}]}


def test_canonical_aliases_and_no_palace_alias():
    aliases = load_team_aliases()
    assert normalize_team_name("West Ham United FC", aliases) == "west ham united"
    assert normalize_team_name("West Ham", aliases) == "west ham united"
    assert normalize_team_name("Wolves", aliases) == "wolverhampton wanderers"
    assert normalize_team_name("Brighton & Hove Albion", aliases) == "brighton and hove albion"
    assert normalize_team_name("Leeds United FC", aliases) == "leeds united"
    assert normalize_team_name("Sunderland AFC", aliases) == "sunderland"
    assert aliases.get("palace") is None


def test_resolve_pm_event_time_reliable_game_start():
    resolved = resolve_pm_event_time(market())
    assert resolved.time_source == "game_start_time"
    assert resolved.parse_status == "PARSED"
    assert not resolved.warning


def test_resolve_pm_event_time_enddate_fallback_and_missing():
    fallback = resolve_pm_event_time(market(start_time="", raw_json={"event": {"endDate": "2026-05-02T16:30:00Z"}, "market": {}}))
    missing = resolve_pm_event_time(market(start_time="", end_time="", raw_json={"event": {}, "market": {}}))
    assert fallback.time_source in {"market_end_time", "event_end_date"}
    assert fallback.warning == "TIME_SOURCE_ENDDATE_FALLBACK"
    assert missing.parse_status == "MISSING"


def test_reliable_time_too_far_rejects():
    rows = [
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-03T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "match_winner", "bookmaker": "Pinnacle", "outcome": "Arsenal", "decimal_odds": "1.5"},
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-03T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "match_winner", "bookmaker": "Pinnacle", "outcome": "Fulham", "decimal_odds": "5.0"},
    ]
    result = match_polymarket_to_external([market()], rows)
    assert any(item["decision"] == "REJECT_TIME_MISMATCH" for item in result["possible_matches"])
    assert not result["matched"]


def test_ou_line_parsing_and_detail_reasons():
    for text in ["O/U 2.5", "Over/Under 2.5", "Total Goals 2.5", "Over 2.5 goals", "Under 2.5 goals"]:
        assert parse_pm_line(text) == pytest.approx(2.5)
    assert over_under_line_detail({"market_type": "over_under", "question": "O/U 2.5"}, odds_group("2.5")) == (1.0, False, "")
    assert over_under_line_detail({"market_type": "over_under", "question": "O/U 3.5"}, odds_group("2.5"))[2] == "REJECT_OVER_UNDER_LINE_MISMATCH"
    assert over_under_line_detail({"market_type": "over_under", "question": "Total goals"}, odds_group("2.5"))[2] == "REJECT_OVER_UNDER_LINE_MISSING"
    assert over_under_line_detail({"market_type": "over_under", "question": "O/U 2.5"}, odds_group(""))[2] == "REJECT_OVER_UNDER_LINE_MISSING"


def test_filter_pm_markets_for_provider_matching_reasons(tmp_path: Path):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    markets = [
        market(market_id="ok"),
        market(market_id="unsupported", market_type="correct_score"),
        market(market_id="closed", closed=True),
        market(market_id="token", clobTokenIds=[]),
        market(market_id="sport", sport="unknown"),
        market(market_id="nobook"),
    ]
    books = [book(market_id="ok")]
    result = filter_pm_markets_for_provider_matching(markets, books, cfg)
    reasons = result["summary"]["filter_reason_counts"]
    assert reasons["SUPPORTED"] == 1
    assert reasons["UNSUPPORTED_MARKET_TYPE"] == 1
    assert reasons["CLOSED_MARKET"] == 1
    assert reasons["INVALID_TOKEN_IDS"] == 1
    assert reasons["UNKNOWN_SPORT"] == 1
    assert reasons["NO_ORDERBOOK"] == 1


def test_no_forbidden_imports_or_secret_strings_in_phase_4d_paths():
    for path in [Path("src/pm_sports/research/football_matching.py"), Path("src/pm_sports/research/football_provider_matching_diagnostics.py")]:
        source = path.read_text(encoding="utf-8")
        for forbidden in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "THE_ODDS_API_KEY=", "Authorization:"]:
            assert forbidden not in source
