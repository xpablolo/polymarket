from __future__ import annotations

import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.clients.odds_provider_base import MissingOddsAPIKeyError
from pm_sports.clients.the_odds_api_client import TheOddsAPIClient, load_mock_odds_fixture, normalize_the_odds_api_odds
from pm_sports.config import load_effective_config
from pm_sports.research.football_odds_provider_collection import collect_football_odds
from pm_sports.research.football_odds_validation import validate_football_odds_csv


def _cfg(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def test_the_odds_api_h2h_normalization_maps_to_match_winner():
    raw = load_mock_odds_fixture("data/examples/the_odds_api_football_mock.json")
    result = normalize_the_odds_api_odds(raw)
    h2h = [row for row in result.rows if row["event_name"] == "Arsenal vs Fulham"]
    assert len(h2h) == 3
    assert {row["market_type"] for row in h2h} == {"match_winner"}
    assert {row["outcome"] for row in h2h} == {"Arsenal", "Draw", "Fulham"}
    assert all(row["source"] == "the_odds_api" for row in h2h)


def test_the_odds_api_totals_normalization_preserves_line():
    raw = load_mock_odds_fixture("data/examples/the_odds_api_football_mock.json")
    result = normalize_the_odds_api_odds(raw)
    totals = [row for row in result.rows if row["market_type"] == "over_under"]
    assert len(totals) == 2
    assert {row["outcome"] for row in totals} == {"Over", "Under"}
    assert {row["line"] for row in totals} == {"2.5"}


def test_invalid_odds_are_skipped_with_warning():
    raw = [
        {
            "id": "bad",
            "sport_key": "soccer_epl",
            "sport_title": "Premier League",
            "commence_time": "2026-05-02T16:30:00Z",
            "home_team": "Arsenal",
            "away_team": "Fulham",
            "bookmakers": [
                {
                    "key": "mock",
                    "title": "Mock",
                    "markets": [
                        {"key": "h2h", "outcomes": [{"name": "Arsenal", "price": 1.0}, {"name": "", "price": 2.0}]},
                    ],
                }
            ],
        }
    ]
    result = normalize_the_odds_api_odds(raw)
    assert result.rows == []
    assert [warning["code"] for warning in result.warnings] == ["INVALID_ODDS_SKIPPED", "INVALID_ODDS_SKIPPED"]


def test_no_api_key_without_mock_clear_error(monkeypatch):
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    with pytest.raises(MissingOddsAPIKeyError, match="THE_ODDS_API_KEY is required unless --mock is used"):
        TheOddsAPIClient(mock=False)


def test_mock_mode_writes_csv_compatible_with_validator(tmp_path):
    cfg = _cfg(tmp_path)
    result = collect_football_odds(
        provider="the_odds_api",
        sport_key="soccer_epl",
        regions="uk,eu",
        markets="h2h,totals",
        odds_format="decimal",
        bookmakers=None,
        mock=True,
        config=cfg,
    )
    latest = result["paths"]["latest_csv"]
    assert latest.exists()
    with latest.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 5
    required = {"timestamp", "event_name", "home_team", "away_team", "start_time", "sport", "league", "market_type", "bookmaker", "outcome", "decimal_odds", "line", "handicap", "source", "notes"}
    assert required <= set(rows[0])
    assert result["paths"]["raw_json"].exists()
    assert result["paths"]["latest_csv_meta"].exists()
    assert result["validation"]["summary"]["valid"] is True


def test_processed_csv_validates_existing_validator(tmp_path):
    cfg = _cfg(tmp_path)
    result = collect_football_odds(provider="the_odds_api", sport_key="soccer_epl", regions="uk", markets="h2h,totals", odds_format="decimal", bookmakers=None, mock=True, config=cfg, validate=False)
    rows, summary, _ = validate_football_odds_csv(result["paths"]["latest_csv"], cfg, tmp_path, save_artifacts=False)
    assert summary["valid"] is True
    assert summary["rows"] == 5
    assert summary["valid_groups"] == 2
    assert {row["market_type"] for row in rows} == {"match_winner", "over_under"}


def test_cli_no_key_without_mock_exits_clear(monkeypatch, tmp_path):
    cfg = _cfg(tmp_path)
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)
    with pytest.raises(SystemExit) as exc:
        cli.collect_football_odds(provider="the_odds_api", mock=False)
    assert "THE_ODDS_API_KEY is required unless --mock is used" in str(exc.value)


def test_provider_collector_path_has_no_broker_or_backtest_imports():
    files = [
        Path("src/pm_sports/clients/odds_provider_base.py"),
        Path("src/pm_sports/clients/the_odds_api_client.py"),
        Path("src/pm_sports/research/football_odds_provider_collection.py"),
    ]
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner"]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in files)
    for term in forbidden:
        assert term not in combined


def test_cli_collect_football_odds_does_not_call_broker_or_backtest(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "load_effective_config", lambda: _cfg(tmp_path))

    def explode(*args, **kwargs):
        raise AssertionError("collect-football-odds must not call broker/backtest")

    monkeypatch.setattr(cli, "_engine_from_config", explode)
    monkeypatch.setattr(cli, "_broker_from_config", explode)
    output = cli.collect_football_odds(provider="the_odds_api", mock=True)
    assert "Safety: external odds read-only only" in output
    assert "validation_valid: True" in output
