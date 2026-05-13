from __future__ import annotations

import csv
import json
from dataclasses import replace
from pathlib import Path

from pm_sports.clients.polymarket_ws import (
    apply_event_to_state,
    book_state_from_initial_snapshot,
    parse_market_ws_message,
    raw_message_from_text,
)
from pm_sports.config import load_effective_config
from pm_sports.research.polymarket_ws_stream import run_polymarket_ws_stream
from pm_sports.research.ws_token_selection import select_ws_tokens


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def test_ws_parser_snapshot_price_trade_unknown_and_parse_error():
    raw = raw_message_from_text(
        json.dumps({"event_type": "book", "asset_id": "t1", "market": "m1", "bids": [{"price": "0.4", "size": "10"}], "asks": [{"price": "0.42", "size": "12"}]}),
        url="mock",
        token_ids=["t1"],
    )
    events = parse_market_ws_message(raw)
    assert events[0].event_type == "book"
    assert events[0].best_bid == 0.4
    assert events[0].best_ask == 0.42
    assert events[0].spread == 0.019999999999999962

    price_events = parse_market_ws_message({"event_type": "price_change", "changes": [{"asset_id": "t1", "side": "BUY", "price": "0.41", "size": "9"}]})
    assert price_events[0].event_type == "price_change"
    assert price_events[0].price == 0.41

    trade_events = parse_market_ws_message({"event_type": "trade", "asset_id": "t1", "price": "0.415", "size": "2"})
    assert trade_events[0].event_type == "trade"
    assert trade_events[0].trade_price == 0.415

    unknown_events = parse_market_ws_message({"event_type": "new_provider_type", "asset_id": "t1", "payload": {"kept": True}})
    assert unknown_events[0].parse_status == "unknown_message_type"
    assert unknown_events[0].raw_json["payload"] == {"kept": True}

    parse_error = parse_market_ws_message(raw_message_from_text("{bad json", url="mock", token_ids=[]))
    assert parse_error[0].parse_status == "parse_error"


def test_book_state_initial_update_empty_and_spread_depth():
    state = book_state_from_initial_snapshot("t1", {"market_id": "m1", "best_bid": 0.4, "best_ask": 0.42, "bid_size": 10, "ask_size": 12, "depth_top": 22})
    assert state.status == "OK"
    assert state.spread == 0.019999999999999962
    assert state.depth_top == 22
    event = parse_market_ws_message({"event_type": "price_change", "asset_id": "t1", "market": "m1", "changes": [{"asset_id": "t1", "side": "BUY", "price": "0.41", "size": "7"}]})[0]
    apply_event_to_state(state, event)
    assert state.best_bid == 0.41
    assert state.bid_size == 7
    assert state.price_change_count == 1
    empty = book_state_from_initial_snapshot("empty", {})
    assert empty.status == "NO_BID_ASK"


def test_token_selection_explicit_ready_and_fallback(tmp_path: Path):
    config = _config(tmp_path)
    explicit = select_ws_tokens(selection_mode="explicit_tokens", token_ids=["a", "b"], max_tokens=1, config=config, data_dir=tmp_path)
    assert [row["token_id"] for row in explicit["tokens"]] == ["a"]

    reports = tmp_path / "reports" / "football_only"
    reports.mkdir(parents=True)
    ready = reports / "football_ready_for_paper_latest.csv"
    with ready.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["token_id", "market_id", "question", "outcome", "eligible_for_paper"])
        writer.writeheader()
        writer.writerow({"token_id": "ready1", "market_id": "m", "question": "q", "outcome": "Yes", "eligible_for_paper": "True"})
    selected = select_ws_tokens(selection_mode="ready_for_paper", token_ids=[], max_tokens=5, config=config, data_dir=tmp_path)
    assert selected["tokens"][0]["token_id"] == "ready1"
    assert selected["fallback_used"] is False

    ready.unlink()
    fv_dir = tmp_path / "processed" / "external_fair_value"
    fv_dir.mkdir(parents=True)
    fv = fv_dir / "external_fair_value_football_latest.csv"
    with fv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["token_id", "market_id", "question", "outcome", "match_decision", "buy_net_edge"])
        writer.writeheader()
        writer.writerow({"token_id": "high1", "market_id": "m", "question": "q", "outcome": "No", "match_decision": "MATCH_HIGH_CONFIDENCE", "buy_net_edge": "0.001"})
    fallback = select_ws_tokens(selection_mode="ready_for_paper", token_ids=[], max_tokens=5, config=config, data_dir=tmp_path)
    assert fallback["tokens"][0]["token_id"] == "high1"
    assert fallback["fallback_used"] is True


def test_polymarket_ws_stream_mock_outputs_meta_safety(tmp_path: Path):
    config = _config(tmp_path)
    fixture = tmp_path / "mock.jsonl"
    fixture.write_text(
        "\n".join(
            [
                json.dumps({"event_type": "book", "asset_id": "mock_token_1", "market": "mock_market", "bids": [{"price": "0.4", "size": "10"}], "asks": [{"price": "0.42", "size": "12"}]}),
                json.dumps({"event_type": "price_change", "changes": [{"asset_id": "mock_token_1", "side": "BUY", "price": "0.41", "size": "7"}]}),
                json.dumps({"event_type": "trade", "asset_id": "mock_token_1", "market": "mock_market", "price": "0.415", "size": "1"}),
                json.dumps({"event_type": "unknown_x", "asset_id": "mock_token_1"}),
            ]
        ),
        encoding="utf-8",
    )
    result = run_polymarket_ws_stream(
        selection_mode="explicit_tokens",
        token_ids=["mock_token_1"],
        max_tokens=5,
        duration_seconds=5,
        max_messages=10,
        mock=True,
        config=config,
        data_dir=tmp_path,
        mock_fixture_path=fixture,
    )
    assert result["metrics"]["messages_processed"] == 4
    assert result["metrics"]["book_states"] == 1
    assert result["states"][0]["best_bid"] == 0.41
    meta = json.loads(Path(result["paths"]["report_meta_json"]).read_text(encoding="utf-8"))
    assert meta["safety_flags"]["user_channel_enabled"] is False
    assert meta["safety_flags"]["orders_enabled"] is False
    assert "API_KEY" not in json.dumps(meta)
    assert Path(result["paths"]["raw_jsonl"]).exists()
    assert Path(result["paths"]["processed_events_csv"]).exists()
    assert Path(result["paths"]["processed_state_csv"]).exists()


def test_ws_path_has_no_forbidden_trading_imports_or_calls():
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key", "Authorization"]
    files = [
        Path("src/pm_sports/clients/polymarket_ws.py"),
        Path("src/pm_sports/data/websocket_store.py"),
        Path("src/pm_sports/research/ws_token_selection.py"),
        Path("src/pm_sports/research/polymarket_ws_stream.py"),
    ]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in files)
    for needle in forbidden:
        assert needle not in combined
