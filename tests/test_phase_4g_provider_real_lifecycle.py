from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from pm_sports.config import load_effective_config
from pm_sports.research import provider_real_lifecycle as prl
from pm_sports.research.lifecycle_token_selection import paper_preview, select_lifecycle_tokens


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path, min_edge_net=0.01, max_spread=0.10)


def test_invalid_provider_validation_stops_before_matching(monkeypatch, tmp_path: Path):
    config = _config(tmp_path)
    monkeypatch.setattr(prl, "load_local_env_if_present", lambda root: False)
    monkeypatch.setattr(prl, "is_secret_loaded", lambda name: False)
    monkeypatch.setattr(prl, "PolymarketGammaClient", lambda *a, **k: object())
    monkeypatch.setattr(prl, "CLOBReadOnlyClient", lambda *a, **k: object())
    monkeypatch.setattr(prl, "collect_market_universe", lambda client, cfg: ([{"market_id": "m", "sport": "football"}], {"universe_profile": "football_only"}))
    monkeypatch.setattr(prl, "save_market_universe", lambda markets, meta, data_dir: {})
    monkeypatch.setattr(prl, "collect_orderbook_snapshots", lambda client, markets, cfg, limit=None: ([{"token_id": "t"}], {"universe_profile": "football_only"}))
    monkeypatch.setattr(prl, "save_orderbook_snapshots", lambda books, meta, data_dir: {})
    monkeypatch.setattr(prl, "collect_football_odds", lambda **kwargs: {"rows": [], "raw_rows_normalized": [], "paths": {}, "validation": {"summary": {"valid": False, "valid_groups": 0}, "paths": {}}})
    monkeypatch.setattr(prl, "match_polymarket_to_external", lambda *a, **k: pytest.fail("matching should not run"))
    result = prl.run_provider_real_lifecycle(config, {"dry_run": True, "market_limit": 1, "orderbook_limit": 1, "mock_provider": True})
    assert result.metrics["stopped_before_matching"] is True
    assert "PROVIDER_VALIDATION_INVALID" in result.errors


def test_lifecycle_selection_sources_and_sell_no_trade(tmp_path: Path):
    config = _config(tmp_path)
    fair_rows = [
        {"token_id": "eligible", "market_id": "m", "candidate_buy": "True", "eligible_for_paper": "True", "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY", "buy_net_edge": "0.02", "implied_prob_devigged": "0.47"},
        {"token_id": "research", "market_id": "m", "candidate_buy": "True", "eligible_for_paper": "False", "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY", "buy_net_edge": "0.02", "implied_prob_devigged": "0.47"},
        {"token_id": "sell", "market_id": "m", "candidate_sell": "True", "match_decision": "MATCH_HIGH_CONFIDENCE", "eligible_for_paper": "False", "buy_net_edge": "0.02"},
    ]
    books = [
        {"token_id": "eligible", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100},
        {"token_id": "research", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100},
        {"token_id": "sell", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100},
    ]
    result = select_lifecycle_tokens(fair_value_rows=fair_rows, orderbooks=books, config=config, data_dir=str(tmp_path), max_tokens=10, include_research_candidates=True, track_high_confidence=True, fallback_executable=False)
    by_token = {row["token_id"]: row for row in result["tokens"]}
    assert by_token["eligible"]["selection_source"] == "ELIGIBLE_FOR_PAPER"
    assert by_token["research"]["selection_source"] == "RESEARCH_CANDIDATE_BUY"
    assert by_token["sell"]["selection_source"] == "HIGH_CONFIDENCE_BOOK_HEALTH"
    assert by_token["sell"]["paper_preview_reason"] == "SELL_CANDIDATE_BLOCKED"


def test_fallback_executable_when_no_candidates(tmp_path: Path):
    config = _config(tmp_path)
    mdir = tmp_path / "processed" / "market_universe" / "football_only"
    odir = tmp_path / "processed" / "orderbooks" / "football_only"
    mdir.mkdir(parents=True)
    odir.mkdir(parents=True)
    (mdir / "latest.jsonl").write_text(json.dumps({"market_id": "m", "sport": "football", "market_type": "match_winner", "clobTokenIds": ["good"], "outcomes": ["Yes"], "enable_order_book": True, "closed": False}) + "\n", encoding="utf-8")
    (odir / "latest.jsonl").write_text(json.dumps({"token_id": "good", "market_id": "m", "sport": "football", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100}) + "\n", encoding="utf-8")
    result = select_lifecycle_tokens(fair_value_rows=[], orderbooks=[], config=config, data_dir=str(tmp_path), max_tokens=5, include_research_candidates=False, track_high_confidence=False, fallback_executable=True)
    assert result["tokens"][0]["selection_source"] == "EXECUTABLE_FALLBACK"
    assert result["tokens"][0]["paper_preview_reason"] == "BOOK_HEALTH_ONLY"


def test_preview_blocks_and_would_open_buy():
    eligible = {"eligible_for_paper": "True", "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY", "buy_net_edge": "0.02", "implied_prob_devigged": "0.47"}
    assert paper_preview(eligible, best_bid=0.4, best_ask=0.42, spread=0.02, depth=100, no_action=False, stale=False) == ("WOULD_OPEN_BUY", "WOULD_OPEN_BUY")
    stale = paper_preview(eligible, best_bid=0.4, best_ask=0.42, spread=0.02, depth=100, no_action=False, stale=True)
    assert stale[1] == "STALE_ORDERBOOK"
    assert paper_preview(eligible, best_bid=None, best_ask=None, spread=None, depth=0, no_action=False, stale=False)[1] == "NO_BID_ASK"
    not_reviewed = dict(eligible, review_status="MISSING")
    assert paper_preview(not_reviewed, best_bid=0.4, best_ask=0.42, spread=0.02, depth=100, no_action=False, stale=False)[1] == "WOULD_OPEN_BUY"


def test_combined_report_meta_no_secrets(tmp_path: Path):
    config = _config(tmp_path)
    paths = prl.save_combined_report([], {"provider_rows": 1}, [], config, tmp_path, provider_paths={})
    meta = json.loads(Path(paths["report_meta_json"]).read_text(encoding="utf-8"))
    text = json.dumps(meta)
    assert "API_KEY" not in text
    assert meta["safety_flags"]["orders_enabled"] is False
    assert meta["safety_flags"]["user_ws_channel"] is False


def test_provider_lifecycle_paths_have_no_forbidden_imports_or_calls():
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key", "Authorization"]
    files = [Path("src/pm_sports/research/provider_real_lifecycle.py"), Path("src/pm_sports/research/lifecycle_token_selection.py")]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in files)
    for needle in forbidden:
        assert needle not in combined
