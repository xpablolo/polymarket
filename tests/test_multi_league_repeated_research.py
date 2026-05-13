from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research import multi_league_repeated_research as loop
from pm_sports.research.consensus_fair_value_diagnostics import consensus_diagnostics
from pm_sports.research.threshold_sensitivity import fee_sensitivity, fee_sensitivity_summary, threshold_sensitivity


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def _preview(token: str, edge: float, *, question: str = "Q", fee_reason: str = "NET_EDGE_TOO_SMALL_AFTER_FEE"):
    return {
        "token_id": token,
        "question": question,
        "outcome": "Yes",
        "external_event_name": "Home vs Away",
        "external_market_type": "match_winner",
        "pm_market_subtype": "full_time_team_win",
        "sport_key": "soccer_epl",
        "bookmaker": "Pinnacle",
        "best_ask": 0.50,
        "gross_edge": edge + 0.0075,
        "net_edge_after_fee": edge,
        "paper_preview_reason": fee_reason,
        "paper_preview_action": "WOULD_OPEN_BUY" if edge >= 0.02 else "WOULD_NOT_TRADE",
    }


def _fake_result(edge: float = 0.01):
    preview = [_preview("t1", edge, question="Best"), _preview("t2", -0.01, question="Bad")]
    return {
        "metrics": {
            "provider_rows": 10,
            "provider_events": 2,
            "valid_groups": 2,
            "raw_pm_markets": 5,
            "clean_pm_markets": 3,
            "fair_value_rows": 4,
            "high_confidence_matches": 2,
            "fair_prob_resolved": 2,
            "research_candidates": 1,
            "would_open_buy": 1 if edge >= 0.02 else 0,
            "positive_net_edge_below_threshold": 1 if 0 < edge < 0.02 else 0,
            "max_net_edge_after_fee": edge,
            "avg_net_edge_after_fee": (edge - 0.01) / 2,
            "paper_preview_counts": {"NET_EDGE_TOO_SMALL_AFTER_FEE": 1},
        },
        "preview_rows": preview,
        "collect": {"validation": {"rows": []}, "rows": []},
        "paths": {},
    }


def test_research_loop_runs_multiple_iterations(monkeypatch, tmp_path: Path):
    cfg = _config(tmp_path)
    calls = []
    def fake_run(config, args):
        calls.append(args)
        return _fake_result(0.01 * len(calls))
    monkeypatch.setattr(loop, "run_provider_real_lifecycle_multi", fake_run)
    result = loop.run_multi_league_repeated_research(cfg, {"iterations": 2, "skip_sleep_for_test": True, "interval_seconds": 1})
    assert len(result.iteration_rows) == 2
    assert result.metrics["iterations_successful"] == 2
    assert result.paths["iterations_csv"].exists()
    assert result.paths["jsonl"].exists()


def test_failed_iteration_logged_and_continues(monkeypatch, tmp_path: Path):
    cfg = _config(tmp_path)
    state = {"n": 0}
    def fake_run(config, args):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("boom")
        return _fake_result(0.03)
    monkeypatch.setattr(loop, "run_provider_real_lifecycle_multi", fake_run)
    result = loop.run_multi_league_repeated_research(cfg, {"iterations": 2, "skip_sleep_for_test": True, "continue_on_error": True})
    assert result.iteration_rows[0]["error_status"] == "ERROR"
    assert result.iteration_rows[1]["error_status"] == "OK"


def test_threshold_sensitivity_counts_rows():
    rows = [_preview("a", 0.021), _preview("b", 0.006), _preview("c", -0.01)]
    out = threshold_sensitivity(rows, thresholds=[0.0, 0.01, 0.02])
    assert [row["would_open_buy_count_at_threshold"] for row in out] == [2, 1, 1]
    assert out[0]["candidates_by_market_type"] == {"match_winner": 2}


def test_fee_sensitivity_computes_net_and_fee_zero_increases_opportunities():
    rows = [{"token_id": "a", "fair_prob": 0.525, "best_ask": 0.50, "gross_edge": 0.025}]
    scenarios = fee_sensitivity(rows, fee_rates=[0.0, 0.03])
    by_fee = {row["fee_rate_scenario"]: row for row in scenarios}
    assert by_fee[0.0]["net_edge_after_fee_scenario"] == 0.025
    assert round(by_fee[0.03]["fee_per_share_scenario"], 4) == 0.0075
    summary = fee_sensitivity_summary(rows, fee_rates=[0.0, 0.03], threshold=0.02)
    assert summary["by_fee"]["fee_0.00"]["above_threshold_count"] >= summary["by_fee"]["fee_0.03"]["above_threshold_count"]


def test_consensus_diagnostics_computes_bookmaker_stats():
    rows = [
        {"external_group_id": "g", "market_type": "match_winner", "outcome": "Home", "bookmaker_key": "pinnacle", "implied_prob_devigged": 0.51, "bookmaker_overround": 0.03, "bookmaker_selected": True},
        {"external_group_id": "g", "market_type": "match_winner", "outcome": "Home", "bookmaker_key": "williamhill", "implied_prob_devigged": 0.55, "bookmaker_overround": 0.05},
        {"external_group_id": "g", "market_type": "match_winner", "outcome": "Home", "bookmaker_key": "coolbet", "implied_prob_devigged": 0.53, "bookmaker_overround": 0.02},
    ]
    out = consensus_diagnostics(rows)
    assert out[0]["median_fair"] == 0.53
    assert round(out[0]["mean_fair"], 4) == 0.53
    assert out[0]["pinnacle_fair"] == 0.51
    assert out[0]["lowest_overround_fair"] == 0.53


def test_persistence_tracker_groups_same_opportunity():
    rows = [dict(_preview("t", 0.01), iteration=1, iteration_timestamp="2026-01-01T00:00:00Z"), dict(_preview("t", 0.03), iteration=2, iteration_timestamp="2026-01-01T00:01:00Z")]
    out = loop.persistence_tracking(rows)
    assert out[0]["times_seen"] == 2
    assert out[0]["times_positive_net_edge"] == 2
    assert out[0]["times_above_0_02"] == 1


def test_latest_aliases_and_metadata_no_secrets(monkeypatch, tmp_path: Path):
    cfg = _config(tmp_path)
    monkeypatch.setattr(loop, "run_provider_real_lifecycle_multi", lambda config, args: _fake_result(0.01))
    result = loop.run_multi_league_repeated_research(cfg, {"iterations": 1, "skip_sleep_for_test": True, "api_key": "bad", "Authorization": "bearer bad"})
    assert result.paths["latest_csv"].exists()
    assert result.paths["latest_markdown"].exists()
    assert result.paths["latest_meta_json"].exists()
    meta = json.loads(Path(result.paths["latest_meta_json"]).read_text())
    params = json.dumps(meta.get("parameters", {})).lower()
    assert "api_key" not in params and "authorization" not in params and "bearer" not in params and "bad" not in params


def test_no_forbidden_imports_or_calls_loop_paths():
    combined = "\n".join(Path(path).read_text() for path in ["src/pm_sports/research/multi_league_repeated_research.py", "src/pm_sports/research/threshold_sensitivity.py", "src/pm_sports/research/consensus_fair_value_diagnostics.py"])
    for needle in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key"]:
        assert needle not in combined
