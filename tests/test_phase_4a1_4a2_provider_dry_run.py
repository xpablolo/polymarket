from __future__ import annotations

import csv
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.clients.the_odds_api_client import safe_response_headers
from pm_sports.config import load_effective_config
from pm_sports.config_secrets import is_secret_loaded, load_local_env_if_present
from pm_sports.research.football_odds_provider_collection import collect_football_odds
from pm_sports.research.football_odds_provider_coverage import generate_football_odds_coverage


def _cfg(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def test_local_env_loading_uses_explicit_path_and_does_not_print_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    (tmp_path / ".env").write_text("THE_ODDS_API_KEY=secret-value-that-must-not-print\n", encoding="utf-8")
    assert load_local_env_if_present(tmp_path) is True
    assert is_secret_loaded("THE_ODDS_API_KEY") is True
    captured = capsys.readouterr()
    assert "secret-value-that-must-not-print" not in captured.out
    assert "secret-value-that-must-not-print" not in captured.err
    source = Path("src/pm_sports/config_secrets.py").read_text(encoding="utf-8")
    assert "dotenv_path=dotenv_path" in source
    assert "find_dotenv" not in source


def test_safe_rate_limit_headers_only():
    headers = {
        "x-requests-remaining": "99",
        "x-requests-used": "1",
        "authorization": "secret",
        "x-api-key": "secret",
    }
    assert safe_response_headers(headers) == {"x-requests-remaining": "99", "x-requests-used": "1"}


def test_provider_metadata_saves_params_headers_and_no_api_key(tmp_path):
    cfg = _cfg(tmp_path)
    result = collect_football_odds(provider="the_odds_api", sport_key="soccer_epl", regions="uk,eu", markets="h2h,totals", odds_format="decimal", bookmakers=None, mock=True, config=cfg)
    meta_path = result["paths"]["report_meta_json"]
    meta_text = meta_path.read_text(encoding="utf-8")
    meta = json.loads(meta_text)
    assert meta["provider"] == "the_odds_api"
    assert meta["provider_mode"] == "mock"
    assert meta["parameters"]["sport_key"] == "soccer_epl"
    assert meta["response_status_code"] == 200
    assert "api_key" not in meta_text.lower()
    assert "THE_ODDS_API_KEY" not in meta_text


def test_coverage_counts_events_groups_bookmakers_and_unmatched_provider_events(tmp_path):
    cfg = _cfg(tmp_path)
    collected = collect_football_odds(provider="the_odds_api", sport_key="soccer_epl", regions="uk", markets="h2h,totals", odds_format="decimal", bookmakers=None, mock=True, config=cfg)
    result = generate_football_odds_coverage(collected["paths"]["latest_csv"], cfg, tmp_path)
    metrics = result["metrics"]
    assert metrics["provider_rows"] == 5
    assert metrics["provider_events"] == 2
    assert metrics["provider_groups"] == 2
    assert metrics["provider_bookmakers"] == ["MockBook UK"]
    assert set(metrics["unmatched_provider_events"]) == {"Arsenal vs Fulham", "Leeds vs Burnley"}
    assert result["paths"]["markdown"].exists()
    assert result["paths"]["meta_json"].exists()


def test_dry_run_mock_end_to_end(monkeypatch, tmp_path):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)
    monkeypatch.setattr(cli, "football_fair_value", lambda odds_csv, review_csv=None: "\n".join([
        "# Football fair value (research-only)",
        "high_confidence_matches: 5",
        "research_candidates: 6",
        "eligible_for_paper: 3",
        "- fair_value.report_markdown: `/tmp/fair.md`",
    ]))
    output = cli.football_provider_dry_run(provider="the_odds_api", mock=True)
    assert "provider_rows: 5" in output
    assert "valid_groups: 2" in output
    assert "provider_events: 2" in output
    assert "matched_high_confidence: 5" in output
    assert "eligible_for_paper: 3" in output
    assert "coverage_report_path:" in output


def test_mock_mode_no_key_required(monkeypatch, tmp_path):
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    result = collect_football_odds(provider="the_odds_api", sport_key="soccer_epl", regions="uk", markets="h2h", odds_format="decimal", bookmakers=None, mock=True, config=_cfg(tmp_path))
    assert len(result["rows"]) == 5


def test_new_provider_commands_have_no_forbidden_execution_imports():
    files = [
        Path("src/pm_sports/config_secrets.py"),
        Path("src/pm_sports/clients/the_odds_api_client.py"),
        Path("src/pm_sports/research/football_odds_provider_collection.py"),
        Path("src/pm_sports/research/football_odds_provider_coverage.py"),
    ]
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner"]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in files)
    for term in forbidden:
        assert term not in combined
