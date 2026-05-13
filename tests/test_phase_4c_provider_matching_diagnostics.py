from __future__ import annotations

import csv
import json
from pathlib import Path

from pm_sports.cli import diagnose_football_provider_matching
from pm_sports.research.football_provider_matching_diagnostics import (
    build_diagnostics_report,
    compare_manual_vs_provider,
    compare_provider_vs_pm,
    bookmaker_coverage_diagnostics,
)


def odds_row(event="Arsenal vs Fulham", home="Arsenal", away="Fulham", market="match_winner", outcome="Arsenal", line="", book="pinnacle", start="2026-05-01T19:00:00Z"):
    return {
        "timestamp": "2026-05-01T10:00:00Z",
        "event_name": event,
        "home_team": home,
        "away_team": away,
        "start_time": start,
        "sport": "football",
        "league": "EPL",
        "market_type": market,
        "external_market_type": market,
        "bookmaker": book.title(),
        "bookmaker_key": book,
        "outcome": outcome,
        "external_outcome": outcome,
        "decimal_odds": "2.0",
        "line": line,
        "source": "test",
    }


def pm_market(question="Will Arsenal FC win on 2026-05-01?", market_type="match_winner", line="", start="2026-05-01T19:00:00Z", market_id="m1"):
    return {
        "market_id": market_id,
        "event_id": "e1",
        "question": question,
        "slug": question.lower().replace(" ", "-"),
        "event_slug": "arsenal-fulham-2026-05-01",
        "start_time": start,
        "sport": "football",
        "league": "premier league",
        "market_type": market_type,
        "line": line,
        "outcomes": ["Yes", "No"],
        "enable_order_book": True,
    }


def orderbook(market_id="m1", has_bid=True, has_ask=True):
    return {"market_id": market_id, "has_bid": has_bid, "has_ask": has_ask, "spread": 0.01, "depth_top": 1000}


def write_csv(path: Path, rows: list[dict]):
    keys = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def write_jsonl(path: Path, rows: list[dict]):
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def test_manual_vs_provider_exact_match():
    rows = compare_manual_vs_provider([odds_row()], [odds_row()], include_provider_only=False)
    assert rows[0]["match_status"] == "EXACT_MATCH"


def test_manual_event_missing_in_provider():
    rows = compare_manual_vs_provider([odds_row(event="Leeds vs Burnley", home="Leeds", away="Burnley")], [odds_row()], include_provider_only=False)
    assert rows[0]["match_status"] == "NO_PROVIDER_MATCH"


def test_provider_event_missing_in_manual():
    rows = compare_manual_vs_provider([], [odds_row()], include_provider_only=True)
    assert rows[0]["match_status"] == "NO_MANUAL_MATCH"


def test_provider_vs_pm_exact_event_market_outcome_line_diagnostic():
    provider = [odds_row(), odds_row(outcome="Draw"), odds_row(outcome="Fulham")]
    rows = compare_provider_vs_pm(provider, [pm_market()], [orderbook()], include_row_level=False)
    assert rows[0]["diagnostic_status"] == "WOULD_MATCH_HIGH_CONFIDENCE"


def test_alias_needed_wolves_wolverhampton():
    provider = [odds_row(event="Wolves vs Arsenal", home="Wolves", away="Arsenal", outcome="Wolves")]
    market = pm_market(question="Will Wolverhampton Wanderers FC win on 2026-05-01?")
    rows = compare_provider_vs_pm(provider, [market], [orderbook()], include_row_level=False)
    assert rows[0]["diagnostic_status"] == "NAME_ALIAS_NEEDED"


def test_time_mismatch():
    provider = [odds_row()]
    market = pm_market(start="2026-05-02T19:00:00Z")
    rows = compare_provider_vs_pm(provider, [market], [orderbook()], include_row_level=False, max_time_diff_minutes=180)
    assert rows[0]["diagnostic_status"] == "TIME_MISMATCH"


def test_ou_exact_line_and_line_mismatch():
    provider = [odds_row(market="over_under", outcome="Over", line="2.5"), odds_row(market="over_under", outcome="Under", line="2.5")]
    exact = compare_provider_vs_pm(provider, [pm_market(question="Arsenal vs. Fulham: O/U 2.5", market_type="over_under", line="2.5")], [orderbook()], include_row_level=False)
    mismatch = compare_provider_vs_pm(provider, [pm_market(question="Arsenal vs. Fulham: O/U 3.5", market_type="over_under", line="3.5")], [orderbook()], include_row_level=False)
    assert exact[0]["diagnostic_status"] == "WOULD_MATCH_HIGH_CONFIDENCE"
    assert mismatch[0]["diagnostic_status"] == "LINE_MISMATCH"


def test_unsupported_pm_market_type():
    rows = compare_provider_vs_pm([odds_row()], [pm_market(market_type="player_market")], [orderbook()], include_row_level=False)
    assert rows[0]["diagnostic_status"] == "UNSUPPORTED_PM_MARKET_TYPE"


def test_bookmaker_coverage_scoring():
    provider = [odds_row(book="pinnacle"), odds_row(outcome="Draw", book="pinnacle"), odds_row(outcome="Fulham", book="pinnacle")]
    diagnostics = compare_provider_vs_pm(provider, [pm_market()], [orderbook()], include_row_level=False)
    rows = bookmaker_coverage_diagnostics(provider, diagnostics)
    assert rows[0]["bookmaker_key"] == "pinnacle"
    assert float(rows[0]["coverage_score"]) > 0


def test_build_report_writes_alias_csv_and_metadata_without_secrets(tmp_path: Path):
    provider_csv = tmp_path / "provider.csv"
    markets_jsonl = tmp_path / "markets.jsonl"
    books_jsonl = tmp_path / "books.jsonl"
    write_csv(provider_csv, [odds_row(event="Wolves vs Arsenal", home="Wolves", away="Arsenal", outcome="Wolves")])
    write_jsonl(markets_jsonl, [pm_market(question="Will Wolverhampton Wanderers FC win on 2026-05-01?")])
    write_jsonl(books_jsonl, [orderbook()])
    result = build_diagnostics_report(provider_odds_csv=provider_csv, pm_markets=markets_jsonl, pm_orderbooks=books_jsonl, manual_odds_csv=None, fair_value_csv=tmp_path / "missing.csv", output_dir=tmp_path)
    assert result["paths"]["alias_suggestions_csv"].exists()
    meta_text = result["paths"]["meta_json"].read_text(encoding="utf-8")
    assert "THE_ODDS_API_KEY" not in meta_text
    assert "Authorization" not in meta_text


def test_command_handles_missing_manual_and_fair_value_csv(tmp_path: Path):
    provider_csv = tmp_path / "provider.csv"
    markets_jsonl = tmp_path / "markets.jsonl"
    books_jsonl = tmp_path / "books.jsonl"
    write_csv(provider_csv, [odds_row(), odds_row(outcome="Draw"), odds_row(outcome="Fulham")])
    write_jsonl(markets_jsonl, [pm_market()])
    write_jsonl(books_jsonl, [orderbook()])
    output = diagnose_football_provider_matching(provider_odds_csv=provider_csv, pm_markets=markets_jsonl, pm_orderbooks=books_jsonl, fair_value_csv=tmp_path / "missing.csv", output_dir=tmp_path)
    assert "manual_rows: 0" in output
    assert "provider_rows: 3" in output


def test_no_forbidden_imports_or_calls_in_diagnostics_path():
    source = Path("src/pm_sports/research/football_provider_matching_diagnostics.py").read_text(encoding="utf-8")
    cli = Path("src/pm_sports/cli.py").read_text(encoding="utf-8")
    start = cli.index("def diagnose_football_provider_matching")
    end = cli.index("def football_provider_dry_run")
    command_source = cli[start:end]
    for forbidden in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner"]:
        assert forbidden not in source
        assert forbidden not in command_source
