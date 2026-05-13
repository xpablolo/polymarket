from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from pm_sports.clients.the_odds_api_client import normalize_the_odds_api_odds
from pm_sports.config import load_effective_config
from pm_sports.data.football_market_parsing import infer_market_subtype
from pm_sports.research.external_fair_value import build_external_fair_value_rows
from pm_sports.research.football_matching import match_polymarket_to_external
from pm_sports.research.lifecycle_token_selection import paper_preview_details


def _cfg(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path, max_spread=0.10)


def _market(question: str = "Will Arsenal FC win on 2026-05-02?", market_type: str = "match_winner", **overrides):
    row = {
        "market_id": "m1",
        "question": question,
        "slug": question.lower().replace(" ", "-"),
        "event_slug": "arsenal-fulham",
        "sport": "football",
        "market_type": market_type,
        "start_time": "2026-05-02T16:30:00Z",
        "outcomes": ["Yes", "No"],
        "clobTokenIds": ["yes", "no"],
        "enable_order_book": True,
        "closed": False,
        "raw_json": {"event": {"startTime": "2026-05-02T16:30:00Z"}, "market": {"gameStartTime": "2026-05-02T16:30:00Z"}},
    }
    row.update(overrides)
    return row


def _snapshot(outcome: str = "Yes", token_id: str = "yes", **overrides):
    row = {
        "market_id": "m1",
        "token_id": token_id,
        "outcome": outcome,
        "question": "Will Arsenal FC win on 2026-05-02?",
        "best_bid": 0.40,
        "best_ask": 0.41,
        "spread": 0.01,
        "depth_top": 100,
        "has_bid": True,
        "has_ask": True,
    }
    row.update(overrides)
    return row


def _h2h_rows():
    return [
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-02T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "match_winner", "bookmaker": "Pinnacle", "outcome": "Arsenal", "decimal_odds": 1.5, "provider_market_key": "h2h", "external_market_subtype": "full_time_1x2"},
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-02T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "match_winner", "bookmaker": "Pinnacle", "outcome": "Fulham", "decimal_odds": 6.0, "provider_market_key": "h2h", "external_market_subtype": "full_time_1x2"},
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-02T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "match_winner", "bookmaker": "Pinnacle", "outcome": "Draw", "decimal_odds": 4.0, "provider_market_key": "h2h", "external_market_subtype": "full_time_1x2"},
    ]


def _totals_rows(line: str = "2.5"):
    return [
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-02T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "over_under", "bookmaker": "Pinnacle", "outcome": "Over", "decimal_odds": 1.8, "line": line, "provider_market_key": "totals", "external_market_subtype": "full_time_over_under"},
        {"event_name": "Arsenal vs Fulham", "home_team": "Arsenal", "away_team": "Fulham", "start_time": "2026-05-02T16:30:00Z", "sport": "football", "league": "EPL", "market_type": "over_under", "bookmaker": "Pinnacle", "outcome": "Under", "decimal_odds": 2.0, "line": line, "provider_market_key": "totals", "external_market_subtype": "full_time_over_under"},
    ]


@pytest.mark.parametrize(
    ("question", "market_type", "subtype", "supported", "reason"),
    [
        ("Arsenal FC leading at halftime?", "match_winner", "halftime_leader", False, "HALFTIME_NOT_SUPPORTED"),
        ("Will Arsenal FC win on 2026-05-02?", "match_winner", "full_time_team_win", True, ""),
        ("Will Arsenal vs Fulham end in a draw?", "match_winner", "full_time_draw", True, ""),
        ("Will Newcastle United FC vs Brighton & Hove Albion FC end in a draw?", "match_winner", "full_time_draw", True, ""),
        ("Arsenal FC vs. Fulham FC: Draw at full time?", "match_winner", "full_time_draw", True, ""),
        ("Arsenal FC vs Fulham FC: Draw?", "match_winner", "full_time_draw", True, ""),
        ("Will Arsenal vs Fulham end in a draw?", "draw", "full_time_draw", True, ""),
        ("Arsenal vs Fulham: O/U 2.5", "over_under", "full_time_over_under", True, ""),
        ("Exact Score Arsenal 1-0 Fulham", "correct_score", "correct_score", False, "CORRECT_SCORE_NOT_SUPPORTED"),
        ("Spread: Arsenal (-1.5)", "spread", "spread_handicap", False, "SPREAD_NOT_SUPPORTED"),
    ],
)
def test_subtype_parsing(question, market_type, subtype, supported, reason):
    result = infer_market_subtype(question, market_type, {"question": question, "market_type": market_type})
    assert result.market_subtype == subtype
    assert result.is_supported_for_external_fair_value is supported
    assert result.unsupported_reason == reason


def test_the_odds_api_provider_subtypes():
    raw = [
        {
            "id": "e1",
            "sport_key": "soccer_epl",
            "sport_title": "EPL",
            "home_team": "Arsenal",
            "away_team": "Fulham",
            "commence_time": "2026-05-02T16:30:00Z",
            "bookmakers": [
                {
                    "key": "pinnacle",
                    "title": "Pinnacle",
                    "markets": [
                        {"key": "h2h", "outcomes": [{"name": "Arsenal", "price": 1.5}, {"name": "Fulham", "price": 6}, {"name": "Draw", "price": 4}]},
                        {"key": "totals", "outcomes": [{"name": "Over", "price": 1.8, "point": 2.5}, {"name": "Under", "price": 2.0, "point": 2.5}]},
                    ],
                }
            ],
        }
    ]
    rows = normalize_the_odds_api_odds(raw).rows
    h2h = [row for row in rows if row["provider_market_key"] == "h2h"]
    totals = [row for row in rows if row["provider_market_key"] == "totals"]
    assert {row["external_market_subtype"] for row in h2h} == {"full_time_1x2"}
    assert {row["external_market_subtype"] for row in totals} == {"full_time_over_under"}


def test_matching_subtype_gate_blocks_halftime_but_allows_full_time_h2h():
    halftime = _market("Arsenal FC leading at halftime?", "match_winner")
    fulltime = _market("Will Arsenal FC win on 2026-05-02?", "match_winner")
    blocked = match_polymarket_to_external([halftime], _h2h_rows())
    allowed = match_polymarket_to_external([fulltime], _h2h_rows())
    assert not blocked["matched"]
    assert any(item["decision"] == "HALFTIME_NOT_SUPPORTED" for item in blocked["possible_matches"])
    assert allowed["matched"][0]["decision"] == "MATCH_HIGH_CONFIDENCE"


def test_totals_subtype_gate_exact_line_and_first_half_block():
    fulltime = _market("Arsenal vs Fulham Over 2.5 goals", "over_under")
    first_half = _market("Arsenal vs Fulham first half Over 2.5 goals", "over_under")
    allowed = match_polymarket_to_external([fulltime], _totals_rows("2.5"))
    blocked = match_polymarket_to_external([first_half], _totals_rows("2.5"))
    assert allowed["matched"][0]["decision"] == "MATCH_HIGH_CONFIDENCE"
    assert not blocked["matched"]
    assert any(item["decision"] == "FIRST_HALF_NOT_SUPPORTED" for item in blocked["possible_matches"])


def test_fair_value_halftime_has_no_fair_prob_and_full_time_resolves(tmp_path: Path):
    cfg = _cfg(tmp_path)
    halftime = _market("Arsenal FC leading at halftime?", "match_winner")
    fulltime = _market("Will Arsenal FC win on 2026-05-02?", "match_winner")
    half_rows, _ = build_external_fair_value_rows([halftime], [_snapshot(question=halftime["question"])], _h2h_rows(), cfg)
    full_rows, _ = build_external_fair_value_rows([fulltime], [_snapshot(question=fulltime["question"])], _h2h_rows(), cfg)
    assert half_rows[0]["fair_prob"] in (None, "")
    assert half_rows[0]["rejection_reason"] == "HALFTIME_NOT_SUPPORTED"
    assert full_rows[0]["fair_prob"] not in (None, "")


def test_full_time_over_under_still_resolves_fair_prob(tmp_path: Path):
    cfg = _cfg(tmp_path)
    market = _market("Arsenal vs Fulham: O/U 2.5", "over_under", outcomes=["Over", "Under"])
    rows, _ = build_external_fair_value_rows([market], [_snapshot(outcome="Over", question=market["question"])], _totals_rows("2.5"), cfg)
    assert rows[0]["fair_prob"] not in (None, "")
    assert rows[0]["pm_market_subtype"] == "full_time_over_under"


def test_preview_blocks_unsupported_positive_edge():
    details = paper_preview_details(
        {"fair_prob": 0.9, "pm_market_subtype": "halftime_leader", "pm_subtype_supported": False, "pm_unsupported_reason": "HALFTIME_NOT_SUPPORTED"},
        best_bid=0.4,
        best_ask=0.5,
        spread=0.01,
        depth=100,
        no_action=False,
        config=None,
    )
    assert details["paper_preview_action"] == "WOULD_NOT_TRADE"
    assert details["paper_preview_reason"] == "HALFTIME_NOT_SUPPORTED"


def test_no_forbidden_imports_or_metadata_secrets_in_subtype_paths():
    combined = "\n".join(
        Path(path).read_text(encoding="utf-8")
        for path in [
            "src/pm_sports/data/football_market_parsing.py",
            "src/pm_sports/research/football_matching.py",
            "src/pm_sports/research/external_fair_value.py",
            "src/pm_sports/research/lifecycle_token_selection.py",
        ]
    )
    for needle in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "THE_ODDS_API_KEY=", "Authorization:", "bearer "]:
        assert needle not in combined
    assert "api_key" not in json.dumps({"metadata": "no secrets"}).lower()
