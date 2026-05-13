from datetime import datetime, timedelta, timezone
from pathlib import Path
from dataclasses import replace

from pm_sports.config import load_effective_config
from pm_sports.research.near_certain.near_certain_cache import update_cache
from pm_sports.research.near_certain.near_certain_filters import NearCertainConfig, detect_keyword_groups, filter_candidate
from pm_sports.research.near_certain.near_certain_scanner import _download_active_markets, normalize_market, run_near_certain_scan
from pm_sports.research.near_certain.near_certain_alpha import assign_alpha_families
from pm_sports.research.near_certain.near_certain_domains import classify_domain
from pm_sports.research.near_certain.near_certain_ladders import find_ladder_anomalies
from pm_sports.research.near_certain.near_certain_sensitivity import build_filter_sensitivity


def _row(**kw):
    base = {"best_ask":0.98,"spread":0.01,"depth_top":150,"volume_24h":0,"volume":20000,"liquidity":2000,"hours_to_expiry":24,"net_return_if_correct":0.01,"category":"economics"}
    base.update(kw)
    return base


def test_price_filter_selects_098_ask():
    assert filter_candidate(_row(), NearCertainConfig())[0]


def test_rejects_095_if_min_price_097():
    ok, reason = filter_candidate(_row(best_ask=0.95), NearCertainConfig(min_price=0.97))
    assert not ok and reason == "PRICE_BELOW_MIN"


def test_no_best_ask_rejects():
    ok, reason = filter_candidate(_row(best_ask=None), NearCertainConfig())
    assert not ok and reason == "NO_BEST_ASK"


def test_net_return_below_threshold_rejects():
    ok, reason = filter_candidate(_row(net_return_if_correct=0.001), NearCertainConfig(min_net_return=0.005))
    assert not ok and reason == "NET_RETURN_BELOW_MIN"


def test_expiry_too_far_rejects():
    ok, reason = filter_candidate(_row(hours_to_expiry=24*30), NearCertainConfig(max_days_to_expiry=14))
    assert not ok and reason == "EXPIRY_TOO_FAR"


def test_expiry_missing_review_reject():
    ok, reason = filter_candidate(_row(hours_to_expiry=None), NearCertainConfig(manual_review_missing_expiry=True))
    assert not ok and reason == "EXPIRY_MISSING_REVIEW"


def test_macro_keywords_detected():
    found = detect_keyword_groups("Official CPI inflation Fed release", NearCertainConfig())
    assert "macro" in found


def test_category_filter_works():
    ok, reason = filter_candidate(_row(category="entertainment"), NearCertainConfig())
    assert not ok and reason in {"CATEGORY_NOT_INCLUDED", "CATEGORY_EXCLUDED"}


def test_sqlite_cache_dedupes_repeated_candidate(tmp_path):
    rows = [{"market_id":"m1","token_id":"t1","confidence_score":80,"best_ask":0.98,"net_return_if_correct":0.01}]
    first = update_cache(rows, data_dir=tmp_path)
    second_rows = [{"market_id":"m1","token_id":"t1","confidence_score":81,"best_ask":0.981,"net_return_if_correct":0.009}]
    second = update_cache(second_rows, data_dir=tmp_path)
    assert first["cache_new"] == 1
    assert second["cache_repeated"] == 1
    assert second_rows[0]["times_seen"] == 2


def test_mock_scan_generates_candidate(tmp_path, monkeypatch):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    result = run_near_certain_scan(config=cfg, market_limit=100, orderbook_limit=20, mock=True, disable_cache=True)
    assert result["metrics"]["candidates"] >= 1
    assert result["metrics"]["markets_requested"] == 100
    assert result["metrics"]["pages_fetched"] == 1
    assert "alpha_family" in result["rows"][0]
    assert result["paths"]["latest_csv"].exists()


def test_full_scan_pagination_partial_on_max_pages():
    class FakeGamma:
        def __init__(self):
            self.calls = []

        def list_markets(self, **params):
            self.calls.append(params)
            offset = int(params["offset"])
            return [
                {"id": f"m{offset + 1}", "conditionId": f"m{offset + 1}"},
                {"id": f"m{offset + 2}", "conditionId": f"m{offset + 2}"},
            ]

    errors = []
    rows, meta = _download_active_markets(FakeGamma(), market_limit=10, errors=errors, full_scan=True, max_pages=2, page_size=2)
    assert len(rows) == 4
    assert meta["pages_fetched"] == 2
    assert meta["next_cursor_end_status"] == "max_pages_reached"
    assert meta["partial_scan"] is True
    assert errors == []


def test_full_scan_keeps_partial_rows_on_rate_limit():
    class FakeGamma:
        def __init__(self):
            self.calls = 0

        def list_markets(self, **params):
            self.calls += 1
            if self.calls == 1:
                return [{"id": "m1", "conditionId": "m1"}]
            raise RuntimeError("HTTP 429 rate limit")

    errors = []
    rows, meta = _download_active_markets(FakeGamma(), market_limit=10, errors=errors, full_scan=True, page_size=1)
    assert [r["id"] for r in rows] == ["m1"]
    assert meta["pages_fetched"] == 1
    assert meta["partial_scan"] is True
    assert meta["next_cursor_end_status"] == "partial_error_rate_limited"
    assert errors[0]["stage"] == "gamma_markets"


def test_low_price_complement_requires_real_no_book_row():
    cfg = NearCertainConfig()
    rows = [
        {"market_id": "m", "token_id": "yes", "outcome": "Yes", "best_ask": 0.02, "best_bid": 0.019, "depth_top": 100, "volume": 50000, "liquidity": 5000, "hours_to_expiry": 24},
        {"market_id": "m", "token_id": "no", "outcome": "No", "best_ask": 0.98, "best_bid": 0.979, "depth_top": 100, "volume": 50000, "liquidity": 5000, "hours_to_expiry": 24},
    ]
    assign_alpha_families(rows, cfg)
    assert rows[1]["alpha_family"] == "LOW_PRICE_COMPLEMENT_NEAR_CERTAIN"
    assert rows[1]["complement_token_id"] == "yes"


def test_sensitivity_outputs_hypothetical_scenarios_without_changing_official():
    rows = [_row(best_ask=0.96, depth_top=50, net_return_if_correct=0.02), _row(best_ask=0.98, depth_top=150, net_return_if_correct=0.01)]
    scenarios = build_filter_sensitivity(rows, NearCertainConfig(min_price=0.97, min_depth_top=100, min_net_return=0.005))
    assert len(scenarios) == 5 * 4 * 5 * 5 * 4
    official = [s for s in scenarios if s["is_official_config"]]
    assert official and official[0]["official_candidate_count"] == 1
    assert all(s["decision_scope"] == "HYPOTHETICAL_DIAGNOSTIC_ONLY" for s in scenarios[:5])


def test_ladder_threshold_anomaly_is_review_only():
    rows = [
        {"run_id": "r", "iteration": 1, "timestamp": "t", "market_id": "m1", "token_id": "t1", "question": "Will Bitcoin be above $100,000 by May 1?", "outcome": "Yes", "category": "crypto", "best_ask": 0.40},
        {"run_id": "r", "iteration": 1, "timestamp": "t", "market_id": "m2", "token_id": "t2", "question": "Will Bitcoin be above $200,000 by May 1?", "outcome": "Yes", "category": "crypto", "best_ask": 0.60},
    ]
    anomalies = find_ladder_anomalies(rows)
    assert anomalies
    assert anomalies[0]["alpha_family"] == "THRESHOLD_LADDER_ANOMALY"
    assert anomalies[0]["recommended_action"] == "REVIEW_MANUALLY"


def test_ladder_date_heuristic_respects_no_outcome_direction():
    rows = [
        {"run_id": "r", "iteration": 1, "timestamp": "t", "market_id": "m1", "token_id": "t1", "question": "Will OpenAI IPO by June 30 2026?", "outcome": "No", "category": "finance", "best_ask": 0.975},
        {"run_id": "r", "iteration": 1, "timestamp": "t", "market_id": "m2", "token_id": "t2", "question": "Will OpenAI IPO by December 31 2026?", "outcome": "No", "category": "finance", "best_ask": 0.71},
    ]
    assert find_ladder_anomalies(rows) == []


def test_domain_classifier_maps_economics_to_macro():
    assert classify_domain({"category": "economics", "question": "Will CPI be above 3%?"}) == "macro"


def test_no_forbidden_execution_imports_in_near_certain():
    root = Path("src/pm_sports/research/near_certain")
    blob = "\n".join(p.read_text() for p in root.glob("*.py"))
    forbidden_patterns = ["import PaperBroker", "from pm_sports.execution.paper_broker", "BacktestEngine(", "PaperTrade(", "import live_paper_runner", "import py_clob_client"]
    assert not any(term in blob for term in forbidden_patterns)
