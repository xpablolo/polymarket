from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.config import load_effective_config
from pm_sports.research.external_fair_value import build_external_fair_value_rows
from pm_sports.research.football_matching import (
    FOOTBALL_POSITIVE_MATCHES_REVIEW_COLUMNS,
    match_polymarket_to_external,
    positive_matches_review_rows,
)
from pm_sports.research.football_odds_template import FOOTBALL_ODDS_TEMPLATE_COLUMNS, build_football_odds_template_rows, save_football_odds_template
from pm_sports.research.football_odds_validation import validate_football_odds_csv


ODDS_COLUMNS = [
    "timestamp",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "external_market_type",
    "bookmaker",
    "external_outcome",
    "decimal_odds",
    "line",
    "handicap",
    "source",
    "notes",
]


def _write_odds(path: Path, rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ODDS_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in ODDS_COLUMNS})
    return path


def _odds_row(
    *,
    event_name: str = "Arsenal vs Chelsea",
    home: str = "Arsenal",
    away: str = "Chelsea",
    start: str = "2026-05-03T16:30:00Z",
    market_type: str = "two_way",
    bookmaker: str = "ExampleBook",
    outcome: str = "Arsenal",
    odds: float = 1.80,
    line: str = "",
    sport: str = "football",
) -> dict[str, object]:
    return {
        "timestamp": "2026-05-01T12:00:00Z",
        "event_name": event_name,
        "home_team": home,
        "away_team": away,
        "start_time": start,
        "sport": sport,
        "league": "Premier League",
        "external_market_type": market_type,
        "bookmaker": bookmaker,
        "external_outcome": outcome,
        "decimal_odds": odds,
        "line": line,
        "handicap": "",
        "source": "test",
        "notes": "",
    }


def _validated_rows(tmp_path: Path, rows: list[dict[str, object]]) -> list[dict[str, object]]:
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    validated, summary, _paths = validate_football_odds_csv(_write_odds(tmp_path / "odds.csv", rows), cfg, tmp_path, save_artifacts=False)
    assert summary["valid"] is True
    return validated


def _pm_market(**overrides: object) -> dict[str, object]:
    market = {
        "market_id": "pm-ars-che",
        "event_id": "pm-event",
        "question": "Arsenal vs Chelsea match winner",
        "slug": "arsenal-vs-chelsea-match-winner",
        "event_slug": "premier-league-arsenal-chelsea",
        "description": "Premier League football full time",
        "rules": "90 minutes only",
        "sport": "football",
        "league": "Premier League",
        "market_type": "match_winner",
        "market_type_confidence": "high",
        "start_time": "2026-05-03T16:30:00Z",
        "end_time": "2026-05-03T18:30:00Z",
        "outcomes": ["Arsenal", "Chelsea"],
        "clobTokenIds": ["tok-ars", "tok-che"],
        "enable_order_book": True,
        "liquidity": 100.0,
        "volume_24h": 100.0,
    }
    market.update(overrides)
    return market


def _snapshot(**overrides: object) -> dict[str, object]:
    snap = {
        "market_id": "pm-ars-che",
        "event_id": "pm-event",
        "token_id": "tok-ars",
        "outcome": "Arsenal",
        "sport": "football",
        "market_type": "match_winner",
        "best_bid": 0.48,
        "best_ask": 0.50,
        "mid": 0.49,
        "spread": 0.02,
        "spread_pct": 0.04,
        "depth_top": 100.0,
        "has_bid": True,
        "has_ask": True,
    }
    snap.update(overrides)
    return snap


def test_football_odds_template_columns_and_manual_review_defaults(tmp_path):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    rows, meta = build_football_odds_template_rows([_pm_market()], [_snapshot()], cfg)
    paths = save_football_odds_template(rows, meta, cfg, tmp_path, output=tmp_path / "manual_odds" / "template.csv")

    with paths["csv"].open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == FOOTBALL_ODDS_TEMPLATE_COLUMNS
        first = next(reader)
    assert first["manual_review_required"] == "TRUE"
    assert first["external_market_type"] == ""


def test_validate_football_odds_csv_invalid_odds_blocks_validity(tmp_path):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    rows = [_odds_row(outcome="Arsenal", odds=1.0), _odds_row(outcome="Chelsea", odds=2.0)]
    validated, summary, paths = validate_football_odds_csv(_write_odds(tmp_path / "bad.csv", rows), cfg, tmp_path)

    assert summary["valid"] is False
    assert "INVALID_DECIMAL_ODDS" in validated[0]["validation_warnings"]
    assert paths["processed_csv"].exists()
    assert paths["report_markdown"].exists()


def test_validation_devig_sums_to_one_for_valid_group(tmp_path):
    rows = _validated_rows(tmp_path, [_odds_row(outcome="Arsenal", odds=1.80), _odds_row(outcome="Chelsea", odds=2.10)])
    assert sum(float(row["implied_prob_devigged"]) for row in rows) == pytest.approx(1.0)
    assert all(row["validation_valid"] for row in rows)


def test_exact_positive_high_confidence(tmp_path):
    rows = _validated_rows(tmp_path, [_odds_row(outcome="Arsenal", odds=1.80), _odds_row(outcome="Chelsea", odds=2.10)])
    result = match_polymarket_to_external([_pm_market()], rows)
    assert result["matched"][0]["decision"] == "MATCH_HIGH_CONFIDENCE"
    assert result["matched"][0]["confidence"] == "high"


def test_alias_positive_high_confidence(tmp_path):
    rows = _validated_rows(
        tmp_path,
        [_odds_row(home="Man City", away="Chelsea", event_name="Man City vs Chelsea", outcome="Man City"), _odds_row(home="Man City", away="Chelsea", event_name="Man City vs Chelsea", outcome="Chelsea", odds=2.30)],
    )
    market = _pm_market(question="Manchester City vs Chelsea match winner", slug="manchester-city-chelsea", outcomes=["Manchester City", "Chelsea"])
    result = match_polymarket_to_external([market], rows, aliases={"man city": "manchester city"})
    assert result["matched"][0]["decision"] == "MATCH_HIGH_CONFIDENCE"


def test_market_type_mismatch_rejection(tmp_path):
    rows = _validated_rows(tmp_path, [_odds_row(market_type="to_advance", outcome="Arsenal"), _odds_row(market_type="to_advance", outcome="Chelsea", odds=2.10)])
    result = match_polymarket_to_external([_pm_market()], rows)
    assert any(item["decision"] == "REJECT_MARKET_TYPE_MISMATCH" for item in result["possible_matches"])
    assert result["unmatched_polymarket"][0]["reason"] == "NO_MATCH"


def test_outcome_mismatch_rejection(tmp_path):
    rows = _validated_rows(tmp_path, [_odds_row(home="Arsenal", away="Chelsea", outcome="Tottenham"), _odds_row(home="Arsenal", away="Chelsea", outcome="Liverpool", odds=2.10)])
    market = _pm_market(outcomes=["Arsenal", "Chelsea"], market_type="two_way")
    result = match_polymarket_to_external([market], rows)
    assert any(item["decision"] == "REJECT_OUTCOME_MISMATCH" for item in result["possible_matches"])


def test_time_mismatch_rejection(tmp_path):
    rows = _validated_rows(tmp_path, [_odds_row(start="2026-05-04T16:30:00Z", outcome="Arsenal"), _odds_row(start="2026-05-04T16:30:00Z", outcome="Chelsea", odds=2.10)])
    result = match_polymarket_to_external([_pm_market()], rows)
    assert any(item["decision"] == "REJECT_TIME_MISMATCH" for item in result["possible_matches"])


def test_ambiguous_match(tmp_path):
    rows = _validated_rows(
        tmp_path,
        [
            _odds_row(outcome="Arsenal", bookmaker="A"),
            _odds_row(outcome="Chelsea", odds=2.10, bookmaker="A"),
            _odds_row(outcome="Arsenal", bookmaker="B", odds=1.85),
            _odds_row(outcome="Chelsea", bookmaker="B", odds=2.05),
        ],
    )
    result = match_polymarket_to_external([_pm_market()], rows)
    assert result["ambiguous_matches"][0]["decision"] == "AMBIGUOUS_MATCH"
    assert not result["matched"]


def test_over_under_line_mismatch(tmp_path):
    rows = _validated_rows(tmp_path, [_odds_row(market_type="over_under", outcome="Over", odds=1.90, line="3.5"), _odds_row(market_type="over_under", outcome="Under", odds=1.95, line="3.5")])
    market = _pm_market(question="Arsenal vs Chelsea over 2.5 goals", slug="arsenal-chelsea-over-25", market_type="over_under", outcomes=["Yes", "No"])
    result = match_polymarket_to_external([market], rows)
    assert any(item["decision"] == "REJECT_OVER_UNDER_LINE_MISMATCH" for item in result["possible_matches"])


def test_football_fair_value_no_broker_backtest_and_zero_real_matches_ok(tmp_path, monkeypatch):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)

    def explode(*args, **kwargs):
        raise AssertionError("football-fair-value must not run broker/backtest")

    monkeypatch.setattr(cli, "_engine_from_config", explode)
    monkeypatch.setattr(cli, "_broker_from_config", explode)
    output = cli.football_fair_value(_write_odds(tmp_path / "odds.csv", [_odds_row(outcome="Arsenal"), _odds_row(outcome="Chelsea", odds=2.10)]))

    assert "pm_football_markets: 0" in output
    assert "candidates: 0" in output
    assert "No usar candidates sin revisión manual previa" in output


def test_manual_review_csv_columns():
    match_result = {
        "matched": [
            {
                "market": _pm_market(),
                "external_group": {"group_id": "ext-1", "event_name": "Arsenal vs Chelsea", "home_team": "Arsenal", "away_team": "Chelsea", "start_time": "2026-05-03T16:30:00Z", "sport": "football", "league": "Premier League", "market_type": "two_way", "bookmaker": "Book", "line": "", "handicap": ""},
                "decision": "MATCH_HIGH_CONFIDENCE",
                "confidence": "high",
                "team_match_score": 1,
                "time_match_score": 1,
                "market_type_match_score": 1,
                "outcome_match_score": 1,
                "final_match_score": 1,
            }
        ],
        "ambiguous_matches": [],
        "unmatched_polymarket": [],
        "unmatched_external": [],
        "possible_matches": [],
    }
    rows = positive_matches_review_rows(match_result)
    assert list(rows[0].keys()) == FOOTBALL_POSITIVE_MATCHES_REVIEW_COLUMNS
    assert rows[0]["review_status"] == "PENDING"


def test_fair_value_high_confidence_only(tmp_path):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    rows = _validated_rows(tmp_path, [_odds_row(outcome="Arsenal", odds=1.50), _odds_row(outcome="Chelsea", odds=3.00)])
    match_result = match_polymarket_to_external([_pm_market(start_time="")], rows)
    fair_rows, _ = build_external_fair_value_rows([_pm_market(start_time="")], [_snapshot()], rows, cfg, match_result=match_result)
    assert match_result["matched"][0]["decision"] != "MATCH_HIGH_CONFIDENCE"
    assert fair_rows[0]["rejection_reason"] == "LOW_MATCH_CONFIDENCE"
    assert fair_rows[0]["candidate"] is False
