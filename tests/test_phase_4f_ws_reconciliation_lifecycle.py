from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from pm_sports.clients.polymarket_ws import apply_event_to_state, book_state_from_initial_snapshot, parse_market_ws_message
from pm_sports.config import load_effective_config
from pm_sports.research.polymarket_ws_stream import reconciliation_status
from pm_sports.research.ws_candidate_lifecycle import build_ws_candidate_lifecycle, lifecycle_reason
from pm_sports.research.ws_token_selection import select_ws_tokens


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path, min_edge_net=0.01, max_spread=0.10)


def test_best_bid_ask_and_price_change_update_book_state():
    state = book_state_from_initial_snapshot("t1", {"best_bid": 0.40, "best_ask": 0.42, "bid_size": 10, "ask_size": 12})
    best = parse_market_ws_message({"event_type": "best_bid_ask", "asset_id": "t1", "best_bid": "0.41", "best_ask": "0.43", "bid_size": "8", "ask_size": "9"})[0]
    apply_event_to_state(state, best)
    assert state.best_bid == 0.41
    assert state.best_ask == 0.43
    assert state.best_bid_ask_count == 1

    price = parse_market_ws_message({"event_type": "price_change", "price_changes": [{"asset_id": "t1", "side": "BUY", "price": "0.415", "size": "7", "best_bid": "0.415", "best_ask": "0.43"}]})[0]
    apply_event_to_state(state, price)
    assert state.best_bid == 0.415
    assert state.best_ask == 0.43
    assert state.price_change_count == 1


def test_book_snapshot_reconstructs_and_size_zero_records_removed_level():
    state = book_state_from_initial_snapshot("t1", {})
    book = parse_market_ws_message({"event_type": "book", "asset_id": "t1", "bids": [{"price": "0.5", "size": "11"}], "asks": [{"price": "0.52", "size": "13"}]})[0]
    apply_event_to_state(state, book)
    assert state.best_bid == 0.5
    assert state.best_ask == 0.52
    assert state.depth_top == 24
    removed = parse_market_ws_message({"event_type": "price_change", "price_changes": [{"asset_id": "t1", "side": "BUY", "price": "0.5", "size": "0"}]})[0]
    assert removed.level_removed is True
    apply_event_to_state(state, removed)
    assert state.removed_level_count == 1
    assert state.best_bid is None


def test_unknown_preserved_and_reconciliation_statuses():
    event = parse_market_ws_message({"event_type": "brand_new", "asset_id": "t1", "payload": {"x": 1}})[0]
    assert event.parse_status == "unknown_message_type"
    assert event.raw_json["payload"] == {"x": 1}
    assert reconciliation_status(0.4, 0.42, 0.4, 0.42) == "MATCH"
    assert reconciliation_status(0.4, 0.42, None, None) == "WS_MISSING_REST_HAS_BOOK"
    assert reconciliation_status(0.4, None, None, 0.42) == "BOTH_ONE_SIDED"
    assert reconciliation_status(0.4, 0.42, 0.41, 0.43) == "DIFF_BID_ASK"


def test_executable_football_selection_selects_and_rejects(tmp_path: Path):
    config = _config(tmp_path)
    mdir = tmp_path / "processed" / "market_universe" / "football_only"
    odir = tmp_path / "processed" / "orderbooks" / "football_only"
    mdir.mkdir(parents=True)
    odir.mkdir(parents=True)
    markets = [
        {"market_id": "m1", "sport": "football", "market_type": "match_winner", "clobTokenIds": ["good", "extreme", "one"], "outcomes": ["Yes", "No", "Draw"], "enable_order_book": True, "closed": False, "question": "good q"},
        {"market_id": "m2", "sport": "football", "market_type": "correct_score", "clobTokenIds": ["badtype"], "outcomes": ["1-0"], "enable_order_book": True, "closed": False, "question": "bad q"},
    ]
    books = [
        {"token_id": "good", "market_id": "m1", "sport": "football", "best_bid": 0.40, "best_ask": 0.42, "spread": 0.02, "depth_top": 100},
        {"token_id": "extreme", "market_id": "m1", "sport": "football", "best_bid": 0.99, "best_ask": 0.995, "spread": 0.005, "depth_top": 100},
        {"token_id": "one", "market_id": "m1", "sport": "football", "best_bid": 0.4, "best_ask": None, "spread": "", "depth_top": 100},
        {"token_id": "badtype", "market_id": "m2", "sport": "football", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100},
    ]
    (mdir / "latest.jsonl").write_text("\n".join(json.dumps(x) for x in markets), encoding="utf-8")
    (odir / "latest.jsonl").write_text("\n".join(json.dumps(x) for x in books), encoding="utf-8")
    result = select_ws_tokens(selection_mode="executable_football", token_ids=[], max_tokens=10, config=config, data_dir=tmp_path)
    assert [r["token_id"] for r in result["tokens"]] == ["good"]
    reasons = {r["token_id"]: r["selection_reason"] for r in result["selection_rows"]}
    assert reasons["good"] == "SELECTED"
    assert reasons["extreme"] == "EXTREME_PRICE"
    assert reasons["one"] == "NO_BID_ASK"
    assert reasons["badtype"] == "UNSUPPORTED_MARKET_TYPE"


def test_candidate_lifecycle_still_lost_no_bidask_and_recovered(tmp_path: Path):
    config = _config(tmp_path)
    fair_dir = tmp_path / "processed" / "external_fair_value"
    fair_dir.mkdir(parents=True)
    (fair_dir / "external_fair_value_football_latest.csv").write_text(
        "token_id,market_id,question,outcome,eligible_for_paper,implied_prob_devigged\n"
        "t_still,m,q,Yes,True,0.60\n"
        "t_lost,m,q,Yes,True,0.43\n"
        "t_nobook,m,q,Yes,True,0.60\n",
        encoding="utf-8",
    )
    states = [
        {"token_id": "t_still", "best_bid": 0.4, "best_ask": 0.5, "spread": 0.1, "depth_top": 10, "update_count": 1, "first_seen_at": "2026-01-01T00:00:00+00:00", "last_updated_at": "2026-01-01T00:00:02+00:00"},
        {"token_id": "t_lost", "best_bid": 0.4, "best_ask": 0.425, "spread": 0.025, "depth_top": 10, "update_count": 1},
        {"token_id": "t_nobook", "best_bid": "", "best_ask": "", "spread": "", "depth_top": 0, "update_count": 1},
    ]
    events = [
        {"token_id": "t_lost", "best_ask": 0.40},
        {"token_id": "t_lost", "best_ask": 0.425},
        {"token_id": "t_still", "best_ask": 0.70},
        {"token_id": "t_still", "best_ask": 0.50},
    ]
    rows = build_ws_candidate_lifecycle(states=states, events=events, config=config, data_dir=tmp_path)
    by_token = {r["token_id"]: r for r in rows}
    assert by_token["t_still"]["reason_if_not_ws"] == "STILL_CANDIDATE"
    assert by_token["t_still"]["recovered_count"] == 1
    assert by_token["t_lost"]["reason_if_not_ws"] == "EDGE_TOO_SMALL"
    assert by_token["t_nobook"]["reason_if_not_ws"] == "NO_BID_ASK"


def test_ws_phase_4f_paths_have_no_forbidden_imports_or_calls():
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key", "Authorization"]
    files = [
        Path("src/pm_sports/clients/polymarket_ws.py"),
        Path("src/pm_sports/data/websocket_store.py"),
        Path("src/pm_sports/research/ws_token_selection.py"),
        Path("src/pm_sports/research/polymarket_ws_stream.py"),
        Path("src/pm_sports/research/ws_candidate_lifecycle.py"),
    ]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in files)
    for needle in forbidden:
        assert needle not in combined
