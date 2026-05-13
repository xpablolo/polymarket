from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research import multi_league_expansion as ml


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def _row(sport_key: str, event: str, market: str = "match_winner", outcome: str = "Home", edge: float | None = None):
    row = {
        "timestamp": "2026-05-02T00:00:00Z",
        "event_name": event,
        "home_team": "Home",
        "away_team": "Away",
        "start_time": "2026-05-03T00:00:00Z",
        "sport": "football",
        "sport_key": sport_key,
        "league": sport_key,
        "market_type": market,
        "bookmaker": "Pinnacle",
        "outcome": outcome,
        "decimal_odds": 2.0,
        "line": "2.5" if market == "over_under" else "",
        "source": "the_odds_api",
        "provider": "the_odds_api",
        "provider_event_id": f"{sport_key}-{event}",
        "bookmaker_key": "pinnacle",
        "external_group_id": f"{sport_key}|{event}|{market}|pinnacle",
    }
    if edge is not None:
        row["net_edge_after_fee"] = edge
    return row


def test_multi_collect_combines_rows_and_metadata(monkeypatch, tmp_path: Path):
    cfg = _config(tmp_path)
    def fake_collect(**kwargs):
        sk = kwargs["sport_key"]
        rows = [_row(sk, "E1", outcome="Home"), _row(sk, "E1", outcome="Away")]
        return {"rows": rows, "raw": [{"id": sk}], "warnings": [], "provider_metadata": {"response_headers_safe": {"x-requests-remaining": "99"}}}
    monkeypatch.setattr(ml, "collect_football_odds", fake_collect)
    monkeypatch.setattr(ml, "validate_football_odds_csv", lambda *a, **k: ([], {"valid": True, "valid_groups": 2, "warning_counts": {}}, {}))
    result = ml.collect_football_odds_multi(provider="the_odds_api", sport_keys=["soccer_epl", "soccer_mls"], regions="uk,eu", markets="h2h", odds_format="decimal", bookmaker_selection_mode="priority", mock=True, config=cfg, data_dir=tmp_path)
    assert len(result["rows"]) == 4
    assert result["metrics"]["requested_sport_keys"] == 2
    assert result["metrics"]["failed_sport_keys"] == 0
    assert result["paths"]["latest_csv"].exists()
    meta = json.loads(Path(result["paths"]["meta_json"]).read_text())
    assert meta["sport_key_statuses"][0]["events"] == 1


def test_multi_collect_one_sport_key_fails_continues(monkeypatch, tmp_path: Path):
    cfg = _config(tmp_path)
    def fake_collect(**kwargs):
        if kwargs["sport_key"] == "bad":
            raise RuntimeError("boom")
        return {"rows": [_row(kwargs["sport_key"], "E1"), _row(kwargs["sport_key"], "E1", outcome="Away")], "raw": [], "warnings": [], "provider_metadata": {}}
    monkeypatch.setattr(ml, "collect_football_odds", fake_collect)
    monkeypatch.setattr(ml, "validate_football_odds_csv", lambda *a, **k: ([], {"valid": True, "valid_groups": 1, "warning_counts": {}}, {}))
    result = ml.collect_football_odds_multi(provider="the_odds_api", sport_keys=["good", "bad", "also_good"], regions="uk", markets="h2h", odds_format="decimal", bookmaker_selection_mode="priority", mock=True, config=cfg, data_dir=tmp_path)
    statuses = {row["sport_key"]: row["status"] for row in result["statuses"]}
    assert statuses["bad"] == "API_ERROR"
    assert statuses["also_good"] == "OK"
    assert result["metrics"]["failed_sport_keys"] == 1


def test_top_opportunities_sorted_and_positive_below_threshold():
    rows = [_row("a", "low", edge=0.001), _row("a", "high", edge=0.02), _row("a", "neg", edge=-0.1)]
    top = ml.top_opportunity_rows(rows)
    assert [row["event_name"] for row in top] == ["high", "low", "neg"]


def test_save_multi_report_no_secret_and_latest(tmp_path: Path):
    cfg = _config(tmp_path)
    paths = ml.save_multi_league_report([_row("a", "E", edge=0.01)], {"would_open_buy": 0}, {"statuses": []}, {}, {}, cfg, tmp_path, parameters={"api_key": "bad", "sport_keys": "a"}, path_groups={})
    assert paths["latest_csv"].exists()
    text = json.dumps(json.loads(Path(paths["latest_meta_json"]).read_text())).lower()
    assert "api_key" not in text and "bad" not in text and "authorization" not in text


def test_provider_real_lifecycle_multi_validation_invalid_stops(monkeypatch, tmp_path: Path):
    cfg = _config(tmp_path)
    monkeypatch.setattr(ml, "PolymarketGammaClient", lambda *a, **k: object())
    monkeypatch.setattr(ml, "CLOBReadOnlyClient", lambda *a, **k: object())
    monkeypatch.setattr(ml, "collect_market_universe", lambda client, cfg: ([{"market_id": "m", "sport": "football"}], {}))
    monkeypatch.setattr(ml, "save_market_universe", lambda *a, **k: {})
    monkeypatch.setattr(ml, "collect_orderbook_snapshots", lambda *a, **k: ([{"token_id": "t", "market_id": "m"}], {}))
    monkeypatch.setattr(ml, "save_orderbook_snapshots", lambda *a, **k: {})
    monkeypatch.setattr(ml, "collect_football_odds_multi", lambda **kwargs: {"rows": [], "statuses": [], "paths": {}, "validation": {"summary": {"valid": False}, "paths": {}}, "metrics": {"provider_rows": 0}})
    result = ml.run_provider_real_lifecycle_multi(cfg, {"dry_run": True, "sport_keys": "a,b", "ws_duration_seconds": 0})
    assert result["metrics"]["stopped_before_matching"] is True
    assert result["errors"] == ["MULTI_VALIDATION_INVALID"]


def test_no_forbidden_imports_or_threshold_loosening():
    text = Path("src/pm_sports/research/multi_league_expansion.py").read_text()
    for needle in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key"]:
        assert needle not in text
    assert "threshold=0" not in text
