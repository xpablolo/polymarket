from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research.lifecycle_token_selection import fee_aware_edge, paper_preview_details
from pm_sports.research import provider_real_lifecycle as prl


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path, max_spread=0.10)


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def test_stale_collected_but_fresh_final_reconciliation_not_stale_orderbook(tmp_path: Path):
    cfg = _config(tmp_path)
    now = datetime.now(timezone.utc)
    fresh = prl.build_book_freshness(
        ws_result={"reconciliation_rows": [{"checked_at": _iso(now), "token_id": "t", "rest_best_bid": 0.40, "rest_best_ask": 0.42, "rest_depth_top": 100, "reconciliation_status": "MATCH"}], "states": []},
        collected_orderbooks=[{"token_id": "t", "timestamp": _iso(now - timedelta(seconds=999)), "best_bid": 0.1, "best_ask": 0.9}],
        selected_tokens=[{"token_id": "t"}],
        config=cfg,
    )
    assert fresh["t"]["book_freshness_source_used"] == "REST_RECONCILIATION"
    assert fresh["t"]["staleness_status"] == "FRESH"
    metrics = prl.staleness_metrics({"provider_metadata": {"request_timestamp": _iso(now)}}, [{"token_id": "t", "timestamp": _iso(now - timedelta(seconds=999))}], {}, cfg, ws_result={}, book_freshness=fresh)
    assert "STALE_ORDERBOOK" not in metrics["stale_counts_by_type"]


def test_no_recon_stale_ws_state_reports_stale_ws(tmp_path: Path):
    cfg = _config(tmp_path)
    now = datetime.now(timezone.utc)
    fresh = prl.build_book_freshness(
        ws_result={"reconciliation_rows": [], "states": [{"token_id": "t", "last_updated_at": _iso(now - timedelta(seconds=999)), "best_bid": 0.40, "best_ask": 0.42}]},
        collected_orderbooks=[],
        selected_tokens=[{"token_id": "t"}],
        config=cfg,
    )
    assert fresh["t"]["staleness_status"] == "STALE_WS_STATE"


def test_stale_odds_and_fair_value_detected(tmp_path: Path):
    cfg = _config(tmp_path)
    now = datetime.now(timezone.utc)
    meta = tmp_path / "fair.csv.meta.json"
    meta.write_text(json.dumps({"generated_at": _iso(now - timedelta(seconds=999))}), encoding="utf-8")
    metrics = prl.staleness_metrics({"provider_metadata": {"request_timestamp": _iso(now - timedelta(seconds=999))}}, [], {"latest_processed_csv_meta": meta}, cfg, ws_result={}, book_freshness={})
    assert metrics["stale_counts_by_type"]["STALE_ODDS"] >= 1
    assert metrics["stale_counts_by_type"]["STALE_FAIR_VALUE"] == 1


def test_preview_source_priority_rest_then_ws(tmp_path: Path):
    cfg = _config(tmp_path)
    now = datetime.now(timezone.utc)
    rest = prl.resolve_book_freshness("t", recon={"checked_at": _iso(now), "rest_best_bid": 0.4, "rest_best_ask": 0.42, "reconciliation_status": "MATCH"}, state={"last_updated_at": _iso(now), "best_bid": 0.3, "best_ask": 0.5}, collected_book={}, now=now, config=cfg)
    assert rest["book_freshness_source_used"] == "REST_RECONCILIATION"
    ws = prl.resolve_book_freshness("t", recon={}, state={"last_updated_at": _iso(now), "best_bid": 0.3, "best_ask": 0.5, "depth_top": 20}, collected_book={}, now=now, config=cfg)
    assert ws["book_freshness_source_used"] == "WS_BOOK_STATE"


def test_fee_formula_and_net_edge_pass_fail(tmp_path: Path):
    cfg = _config(tmp_path)
    edge = fee_aware_edge(fair_prob=0.47, executable_buy_price=0.42, config=cfg)
    assert round(edge["estimated_fee_per_share"], 6) == round(0.03 * 0.42 * 0.58, 6)
    assert edge["net_edge_after_fee"] > 0.02
    passed = paper_preview_details({"eligible_for_paper": "True", "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY", "implied_prob_devigged": "0.47"}, best_bid=0.40, best_ask=0.42, spread=0.02, depth=100, no_action=False, config=cfg)
    assert passed["paper_preview_action"] == "WOULD_OPEN_BUY"
    failed = paper_preview_details({"eligible_for_paper": "True", "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY", "implied_prob_devigged": "0.44"}, best_bid=0.40, best_ask=0.42, spread=0.02, depth=100, no_action=False, config=cfg)
    assert failed["paper_preview_reason"] == "NET_EDGE_TOO_SMALL_AFTER_FEE"


def test_lifecycle_mode_fair_value_tracking_vs_book_health(tmp_path: Path):
    cfg = _config(tmp_path)
    fair = paper_preview_details({"eligible_for_paper": "False", "implied_prob_devigged": "0.45"}, best_bid=0.40, best_ask=0.42, spread=0.02, depth=100, no_action=False, config=cfg)
    assert fair["lifecycle_mode"] == "FAIR_VALUE_TRACKING"
    book = paper_preview_details({"eligible_for_paper": "False"}, best_bid=0.40, best_ask=0.42, spread=0.02, depth=100, no_action=False, config=cfg)
    assert book["lifecycle_mode"] == "BOOK_HEALTH_ONLY"


def test_combined_metadata_params_no_secrets(tmp_path: Path):
    cfg = _config(tmp_path)
    paths = prl.save_combined_report([], {"provider_rows": 1}, [], cfg, tmp_path, parameters={"sport_key": "soccer_epl", "THE_ODDS_API_KEY": "bad"})
    meta = json.loads(Path(paths["report_meta_json"]).read_text(encoding="utf-8"))
    text = json.dumps(meta)
    assert "bad" not in text
    assert "THE_ODDS_API_KEY" not in text
    assert meta["parameters"]["sport_key"] == "soccer_epl"


def test_provider_lifecycle_4g1_paths_have_no_forbidden_imports_or_calls():
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key"]
    combined = "\n".join(Path(path).read_text(encoding="utf-8") for path in ["src/pm_sports/research/provider_real_lifecycle.py", "src/pm_sports/research/lifecycle_token_selection.py"])
    for needle in forbidden:
        assert needle not in combined
