from __future__ import annotations

import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.config import load_effective_config
from pm_sports.data.loaders import load_external_odds_csv
from pm_sports.data.market_universe import (
    NO_FOOTBALL_MARKETS_MESSAGE,
    collect_market_universe,
    infer_market_type,
    infer_market_type_with_confidence,
)
from pm_sports.data.orderbook_store import collect_orderbook_snapshots
from pm_sports.research.external_fair_value import build_external_fair_value_rows, candidate_rejection_reason
from pm_sports.research.football_matching import match_polymarket_to_external, normalize_team_name


REQUIRED_ODDS_FIELDS = [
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
    "event_id_external",
    "source",
    "is_live",
    "period",
    "line",
    "handicap",
    "raw_json",
]


def _write_odds_csv(path: Path, rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REQUIRED_ODDS_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in REQUIRED_ODDS_FIELDS})
    return path


def _external_row(
    *,
    event_id: str = "ars-che",
    event_name: str = "Arsenal vs Chelsea",
    home: str = "Arsenal",
    away: str = "Chelsea",
    start: str = "2026-05-03T16:30:00Z",
    league: str = "Premier League",
    market_type: str = "two_way",
    bookmaker: str = "ExampleBook",
    outcome: str,
    odds: float,
    line: str = "",
) -> dict[str, object]:
    return {
        "timestamp": "2026-05-01T12:00:00Z",
        "event_name": event_name,
        "home_team": home,
        "away_team": away,
        "start_time": start,
        "sport": "football",
        "league": league,
        "market_type": market_type,
        "bookmaker": bookmaker,
        "outcome": outcome,
        "decimal_odds": odds,
        "event_id_external": event_id,
        "source": "test",
        "is_live": "false",
        "period": "full_time",
        "line": line,
        "handicap": "",
        "raw_json": "",
    }


def _pm_market(**overrides: object) -> dict[str, object]:
    market = {
        "market_id": "pm-ars-che",
        "event_id": "pm-event",
        "question": "Arsenal vs Chelsea match winner",
        "slug": "arsenal-vs-chelsea-match-winner",
        "event_slug": "premier-league-arsenal-chelsea",
        "description": "Premier League football",
        "sport": "football",
        "league": "Premier League",
        "market_type": "match_winner",
        "start_time": "2026-05-03T16:30:00Z",
        "outcomes": ["Arsenal", "Chelsea"],
        "clobTokenIds": ["tok-ars", "tok-che"],
        "enable_order_book": True,
        "liquidity": 100.0,
        "volume_24h": 100.0,
    }
    market.update(overrides)
    return market


def test_zero_football_universe_and_orderbooks_report_exact_notice(tmp_path):
    class FakeClient:
        def list_sports(self):
            return []

        def list_events(self, **kwargs):
            return [
                {
                    "id": "nba-event",
                    "category": "sports",
                    "tags": [{"label": "NBA"}],
                    "markets": [
                        {
                            "id": "nba-market",
                            "question": "Lakers vs Celtics",
                            "clobTokenIds": '["nba-token"]',
                            "enableOrderBook": True,
                            "active": True,
                            "closed": False,
                        }
                    ],
                }
            ]

        def iter_active_events(self, *args, **kwargs):
            return []

        def iter_active_markets(self, *args, **kwargs):
            return []

    cfg = replace(
        load_effective_config(),
        data_dir=tmp_path,
        data_collection_football_only=True,
        data_collection_sports_only=True,
    )

    markets, market_meta = collect_market_universe(FakeClient(), cfg)  # type: ignore[arg-type]
    snapshots, orderbook_meta = collect_orderbook_snapshots(FakeClient(), markets, cfg)  # type: ignore[arg-type]

    assert markets == []
    assert snapshots == []
    assert market_meta["notices"] == [NO_FOOTBALL_MARKETS_MESSAGE]
    assert orderbook_meta["notices"] == [NO_FOOTBALL_MARKETS_MESSAGE]
    assert market_meta["universe_profile"] == "football_only"
    assert market_meta["filters_applied"]["football_only"] is True


def test_infer_market_type_covers_requested_football_types_with_confidence():
    cases = {
        "Will Boca win the match vs River?": "match_winner",
        "Will the match end in a draw?": "draw",
        "Arsenal or draw double chance?": "double_chance",
        "Will Argentina advance to the final?": "to_advance",
        "Who will win Group A?": "group_winner",
        "Who will win the tournament?": "tournament_winner",
        "Who will score the next goal?": "next_goal",
        "Both teams to score?": "both_teams_to_score",
        "Over 2.5 goals?": "over_under",
        "Will Chelsea keep a clean sheet?": "clean_sheet",
        "Will Messi score?": "player_market",
        "Top goalscorer at the World Cup?": "top_goalscorer",
        "Correct score Arsenal vs Chelsea?": "correct_score",
        "Random politics market": "unknown",
    }
    for question, expected in cases.items():
        market_type, confidence = infer_market_type_with_confidence(question=question, outcomes=["Yes", "No"])
        assert market_type == expected
        assert confidence in {"high", "medium", "low"}
        assert infer_market_type(question=question, outcomes=["Yes", "No"]) == expected


def test_external_odds_csv_devig_valid_and_invalid_groups(tmp_path):
    odds_csv = _write_odds_csv(
        tmp_path / "odds.csv",
        [
            _external_row(market_type="1X2", outcome="Arsenal", odds=2.10),
            _external_row(market_type="1X2", outcome="Draw", odds=3.40),
            _external_row(market_type="1X2", outcome="Chelsea", odds=3.60),
            _external_row(event_id="bad", event_name="Bad odds", market_type="two_way", outcome="Home", odds=1.00),
        ],
    )

    rows = load_external_odds_csv(odds_csv)
    valid = [row for row in rows if row["event_id_external"] == "ars-che"]
    invalid = [row for row in rows if row["event_id_external"] == "bad"]

    assert len(valid) == 3
    assert all(row["valid_market_group"] is True for row in valid)
    assert sum(row["implied_prob_devigged"] for row in valid) == pytest.approx(1.0)
    assert all(row["overround"] is not None for row in valid)
    assert invalid[0]["valid_market_group"] is False
    assert "incomplete two_way market group" in invalid[0]["warning"]
    assert "invalid decimal_odds" in invalid[0]["warning"]


def test_name_normalization_removes_accents_suffixes_and_applies_aliases():
    aliases = {"bayern munchen": "bayern munich", "man city": "manchester city"}

    assert normalize_team_name("Bayern München F.C.", aliases) == "bayern munich"
    assert normalize_team_name("Man City", aliases) == "manchester city"
    assert normalize_team_name("Real Madrid CF", {}) == "real madrid"


def test_matching_match_unmatch_and_ambiguous_are_conservative(tmp_path):
    market = _pm_market()
    matching_rows = [
        _external_row(outcome="Arsenal", odds=1.80),
        _external_row(outcome="Chelsea", odds=2.10),
    ]
    no_match_rows = [
        _external_row(event_id="rma-bar", event_name="Real Madrid vs Barcelona", home="Real Madrid", away="Barcelona", outcome="Real Madrid", odds=1.80),
        _external_row(event_id="rma-bar", event_name="Real Madrid vs Barcelona", home="Real Madrid", away="Barcelona", outcome="Barcelona", odds=2.10),
    ]
    ambiguous_rows = matching_rows + [
        _external_row(bookmaker="SecondBook", outcome="Arsenal", odds=1.83),
        _external_row(bookmaker="SecondBook", outcome="Chelsea", odds=2.05),
    ]

    matched = match_polymarket_to_external([market], load_external_odds_csv(_write_odds_csv(tmp_path / "match_rows.csv", matching_rows)))
    unmatched = match_polymarket_to_external([market], load_external_odds_csv(_write_odds_csv(tmp_path / "no_match_rows.csv", no_match_rows)))
    ambiguous = match_polymarket_to_external([market], load_external_odds_csv(_write_odds_csv(tmp_path / "ambiguous_rows.csv", ambiguous_rows)))

    assert len(matched["matched"]) == 1
    assert matched["matched"][0]["confidence"] == "high"
    assert unmatched["unmatched_polymarket"][0]["reason"] == "NO_MATCH"
    assert len(ambiguous["matched"]) == 0
    assert ambiguous["ambiguous_matches"][0]["reason"] == "AMBIGUOUS_MATCH"


def test_external_fair_value_candidate_and_rejection_reasons(tmp_path):
    odds_csv = _write_odds_csv(
        tmp_path / "odds.csv",
        [
            _external_row(outcome="Arsenal", odds=1.50),
            _external_row(outcome="Chelsea", odds=3.00),
        ],
    )
    external_rows = load_external_odds_csv(odds_csv)
    cfg = replace(load_effective_config(), data_dir=tmp_path, min_edge_net=0.01, max_spread=0.10)
    snapshots = [
        {
            "market_id": "pm-ars-che",
            "token_id": "tok-ars",
            "outcome": "Arsenal",
            "best_bid": 0.48,
            "best_ask": 0.50,
            "mid": 0.49,
            "spread": 0.02,
            "depth_top": 100.0,
            "sport": "football",
            "market_type": "match_winner",
        }
    ]

    rows, match_result = build_external_fair_value_rows([_pm_market()], snapshots, external_rows, cfg)

    assert len(match_result["matched"]) == 1
    assert rows[0]["candidate"] is True
    assert rows[0]["buy_net_edge"] == pytest.approx(rows[0]["implied_prob_devigged"] - 0.50)
    assert rows[0]["rejection_reason"] == ""

    base = dict(rows[0])
    assert candidate_rejection_reason(dict(base, match_status="ambiguous"), cfg) == "AMBIGUOUS_MATCH"
    assert candidate_rejection_reason(dict(base, match_status="unmatched"), cfg) == "NO_MATCH"
    assert candidate_rejection_reason(dict(base, market_type="player_market", external_market_type="player_market"), cfg) == "MARKET_TYPE_NOT_ALLOWED"
    assert candidate_rejection_reason(dict(base, match_confidence="medium"), cfg) == "LOW_MATCH_CONFIDENCE"
    assert candidate_rejection_reason(dict(base, best_bid=None), cfg) == "NO_BID_ASK"
    assert candidate_rejection_reason(dict(base, spread=0.50), cfg) == "SPREAD_TOO_WIDE"
    assert candidate_rejection_reason(dict(base, depth_top=0.0), cfg) == "ZERO_DEPTH"
    assert candidate_rejection_reason(dict(base, overround=0.50), cfg) == "OVERROUND_TOO_HIGH"
    assert candidate_rejection_reason(dict(base, edge_net=0.0), cfg) == "EDGE_TOO_SMALL"


def test_cli_example_odds_csv_and_football_fair_value_zero_markets(tmp_path, monkeypatch):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)

    load_output = cli.load_odds_csv("data/examples/external_odds_football_example.csv")
    fair_output = cli.football_fair_value("data/examples/external_odds_football_example.csv")

    assert "rows_loaded: 10" in load_output
    assert "Safety: local CSV only" in load_output
    assert NO_FOOTBALL_MARKETS_MESSAGE in fair_output
    assert "candidates: 0" in fair_output
    assert (tmp_path / "processed" / "external_odds" / "latest.csv").exists()
    assert (tmp_path / "reports" / "football_only").exists()
