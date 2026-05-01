from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.data.market_universe import collect_market_universe, infer_market_type, infer_sport, normalize_market, parse_clob_token_ids
from pm_sports.data.orderbook_store import collect_orderbook_snapshots, extract_token_records, parse_orderbook
from pm_sports.research.market_quality import quality_score


def test_normalize_market_complete_extracts_real_fields():
    raw = {
        "id": "m1",
        "conditionId": "cond1",
        "slug": "arsenal-vs-chelsea",
        "question": "Will Arsenal beat Chelsea?",
        "description": "Premier League match",
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.55", "0.45"]',
        "clobTokenIds": '["111", "222"]',
        "liquidity": "123.4",
        "volume24hr": "56.7",
        "active": True,
        "closed": False,
        "enableOrderBook": True,
        "resolutionSource": "official",
        "tags": [{"label": "Premier League"}],
    }
    event = {"id": "e1", "slug": "premier-league", "category": "sports", "tags": [{"label": "Soccer"}]}

    market = normalize_market(raw, event=event)

    assert market["market_id"] == "m1"
    assert market["event_id"] == "e1"
    assert market["condition_id"] == "cond1"
    assert market["sport"] == "football"
    assert market["league"] == "premier league"
    assert market["market_type"] == "match_winner"
    assert market["outcomes"] == ["Yes", "No"]
    assert market["outcomePrices"] == ["0.55", "0.45"]
    assert market["clobTokenIds"] == ["111", "222"]
    assert market["liquidity"] == 123.4
    assert market["volume_24h"] == 56.7
    assert market["enable_order_book"] is True
    assert market["raw_json"]["market"] is raw


def test_normalize_market_missing_fields_uses_unknown_defaults():
    market = normalize_market({"id": "m2", "question": "Some question"})

    assert market["market_id"] == "m2"
    assert market["sport"] == "unknown"
    assert market["market_type"] == "unknown"
    assert market["clobTokenIds"] == []
    assert market["liquidity"] == 0.0
    assert market["volume_24h"] == 0.0
    assert market["active"] is True
    assert market["closed"] is False


def test_infer_sport_football_from_metadata():
    assert infer_sport(tags=["Sports", "UEFA Champions League"], metadata_text="Real Madrid vs PSG") == "football"
    assert infer_sport({"sport": "soccer"}) == "football"


def test_infer_sport_avoids_substring_false_positives():
    assert infer_sport(metadata_text="Emmanuel Macron out by June 30, 2026?") == "unknown"
    assert infer_sport(metadata_text="NATO/EU troops fighting in Ukraine conflict") == "unknown"


def test_infer_market_type_supported_patterns():
    assert infer_market_type(question="Will Boca win the match vs River?", outcomes=["Yes", "No"]) == "match_winner"
    assert infer_market_type(question="Will Argentina advance to the final?") == "to_advance"
    assert infer_market_type(question="Who will score the next goal?") == "next_goal"
    assert infer_market_type(question="Over 2.5 goals?") == "over_under"
    assert infer_market_type(question="Who will win Group A?") == "group_winner"
    assert infer_market_type(question="Who will win the tournament?") == "tournament_winner"
    assert infer_market_type(question="Will Messi score?") == "player_market"
    assert infer_market_type(question="Random politics market") == "unknown"


def test_parse_clob_token_ids_string_list_and_plain():
    assert parse_clob_token_ids('["1", "2"]')[0] == ["1", "2"]
    assert parse_clob_token_ids(["1", 2, ""])[0] == ["1", "2"]
    assert parse_clob_token_ids("123")[0] == ["123"]


def test_orderbook_parsing_normal_no_bids_no_asks_and_zero_depth():
    normal = parse_orderbook(
        {"asset_id": "t1", "timestamp": "1700000000000", "bids": [{"price": "0.45", "size": "10"}], "asks": [{"price": "0.50", "size": "20"}]},
        token_record={"market_id": "m1", "token_id": "t1", "outcome": "Yes"},
    )
    assert normal["best_bid"] == 0.45
    assert normal["best_ask"] == 0.50
    assert normal["bid_size"] == 10.0
    assert normal["ask_size"] == 20.0
    assert normal["mid"] == 0.475
    assert round(normal["spread"], 2) == 0.05
    assert normal["depth_top"] == 30.0

    no_bids = parse_orderbook({"asset_id": "t2", "bids": [], "asks": [{"price": "0.5", "size": "1"}]}, token_record={"market_id": "m1", "token_id": "t2"})
    assert no_bids["has_bid"] is False
    assert no_bids["has_ask"] is True

    no_asks = parse_orderbook({"asset_id": "t3", "bids": [{"price": "0.4", "size": "1"}], "asks": []}, token_record={"market_id": "m1", "token_id": "t3"})
    assert no_asks["has_bid"] is True
    assert no_asks["has_ask"] is False

    zero = parse_orderbook({"asset_id": "t4", "bids": [], "asks": []}, token_record={"market_id": "m1", "token_id": "t4"})
    assert zero["zero_depth"] is True
    assert zero["depth_top"] == 0.0


def test_collect_orderbooks_handles_client_errors_without_exploding(tmp_path):
    class FakeClient:
        def get_order_book(self, token_id: str):
            if token_id == "bad":
                raise RuntimeError("rate limited")
            return {"asset_id": token_id, "bids": [{"price": "0.4", "size": "2"}], "asks": [{"price": "0.5", "size": "3"}]}

    cfg = replace(load_effective_config(), data_dir=tmp_path, data_collection_clob_snapshot_limit=2)
    markets = [{"market_id": "m", "clobTokenIds": ["good", "bad"], "outcomes": ["Yes", "No"], "enable_order_book": True}]

    snapshots, meta = collect_orderbook_snapshots(FakeClient(), markets, cfg)  # type: ignore[arg-type]

    assert len(snapshots) == 2
    assert snapshots[0]["token_id"] == "good"
    assert snapshots[1]["error"].startswith("RuntimeError")
    assert meta["errors_by_type"] == {"RuntimeError": 1}


def test_extract_token_records_maps_outcomes():
    records = extract_token_records([{"market_id": "m1", "clobTokenIds": ["a", "b"], "outcomes": ["Yes", "No"]}])

    assert records[0]["token_id"] == "a"
    assert records[0]["outcome"] == "Yes"
    assert records[1]["token_id"] == "b"
    assert records[1]["outcome"] == "No"


def test_market_quality_score_rewards_tight_spread_depth_liquidity():
    market = {"market_id": "m1", "liquidity": 5000, "volume_24h": 5000}
    good = [{"market_id": "m1", "has_bid": True, "has_ask": True, "spread_pct": 0.02, "depth_top": 1000}]
    bad = [{"market_id": "m1", "has_bid": False, "has_ask": False, "spread_pct": None, "depth_top": 0}]

    assert quality_score(market, good) > quality_score(market, bad)


def test_artifact_meta_json_generated_for_market_orderbook_and_quality(tmp_path):
    import json

    from pm_sports.data.market_universe import save_market_universe
    from pm_sports.data.orderbook_store import save_orderbook_snapshots
    from pm_sports.research.market_quality import generate_market_quality_report

    cfg = replace(load_effective_config(), data_dir=tmp_path)
    market = {
        "market_id": "m1",
        "event_id": "e1",
        "question": "Will Arsenal beat Chelsea?",
        "sport": "football",
        "market_type": "match_winner",
        "enable_order_book": True,
        "clobTokenIds": ["t1"],
        "outcomes": ["Yes"],
        "liquidity": 10.0,
        "volume_24h": 20.0,
        "raw_json": {"id": "m1"},
    }
    base_meta = {
        "downloaded_at": "2026-05-01T00:00:00+00:00",
        "effective_config": cfg.to_dict(),
        "config_hash": cfg.config_hash,
        "source_endpoints": ["GET /events"],
        "errors": [],
        "command": "collect-markets",
        "parameters": {"market_limit": 1},
    }

    market_paths = save_market_universe([market], base_meta, tmp_path)
    market_sidecar = market_paths["processed_csv_meta"]
    payload = json.loads(market_sidecar.read_text())
    assert payload["artifact_path"].endswith(".csv")
    assert payload["row_count"] == 1
    assert payload["config_hash"] == cfg.config_hash
    assert payload["paper_mode"] is True
    assert payload["live_trading_enabled"] is False
    assert payload["command"] == "collect-markets"
    assert payload["source_endpoints"] == ["GET /events"]

    snapshot = parse_orderbook(
        {"asset_id": "t1", "bids": [{"price": "0.4", "size": "2"}], "asks": [{"price": "0.5", "size": "3"}]},
        token_record={"market_id": "m1", "token_id": "t1", "sport": "football", "market_type": "match_winner", "liquidity": 10.0, "volume_24h": 20.0},
    )
    orderbook_meta = dict(base_meta, command="collect-orderbooks", source_endpoints=["GET /book"])
    orderbook_paths = save_orderbook_snapshots([snapshot], orderbook_meta, tmp_path)
    assert json.loads(orderbook_paths["processed_jsonl_meta"].read_text())["command"] == "collect-orderbooks"

    quality_paths = generate_market_quality_report([market], [snapshot], cfg, data_dir=tmp_path)
    quality_meta = json.loads(quality_paths["csv_meta"].read_text())
    assert quality_meta["command"] == "market-quality"
    assert quality_meta["row_count"] == 1
    assert "filters_applied" in quality_meta


def test_football_only_filter_keeps_only_football_markets(tmp_path):
    class FakeClient:
        def list_sports(self):
            return []

        def list_events(self, **kwargs):
            return [
                {
                    "id": "e1",
                    "category": "sports",
                    "tags": [{"label": "Soccer"}],
                    "markets": [
                        {"id": "m-football", "question": "Real Madrid vs Barcelona", "clobTokenIds": '["t1"]', "enableOrderBook": True, "active": True, "closed": False, "liquidity": 1, "volume24hr": 1}
                    ],
                },
                {
                    "id": "e2",
                    "category": "sports",
                    "tags": [{"label": "NBA"}],
                    "markets": [
                        {"id": "m-basket", "question": "Lakers vs Celtics", "clobTokenIds": '["t2"]', "enableOrderBook": True, "active": True, "closed": False, "liquidity": 1, "volume24hr": 1}
                    ],
                },
            ]

        def iter_active_markets(self, *args, **kwargs):
            return []

    cfg = replace(load_effective_config(), data_dir=tmp_path, data_collection_football_only=True, data_collection_sports_only=True)
    markets, _meta = collect_market_universe(FakeClient(), cfg)  # type: ignore[arg-type]

    assert [market["market_id"] for market in markets] == ["m-football"]
    assert all(market["sport"] == "football" for market in markets)


def test_sports_only_filter_removes_unknown_non_sports(tmp_path):
    class FakeClient:
        def list_events(self, **kwargs):
            return [
                {
                    "id": "e1",
                    "category": "sports",
                    "tags": [{"label": "Tennis"}],
                    "markets": [
                        {"id": "m-tennis", "question": "Will Alcaraz win?", "clobTokenIds": '["t1"]', "enableOrderBook": True, "active": True, "closed": False}
                    ],
                },
                {
                    "id": "e2",
                    "category": "politics",
                    "markets": [
                        {"id": "m-politics", "question": "Election outcome?", "clobTokenIds": '["t2"]', "enableOrderBook": True, "active": True, "closed": False}
                    ],
                },
            ]

        def iter_active_markets(self, *args, **kwargs):
            return []

    cfg = replace(load_effective_config(), data_dir=tmp_path, data_collection_sports_only=True, data_collection_football_only=False)
    markets, _meta = collect_market_universe(FakeClient(), cfg)  # type: ignore[arg-type]

    assert [market["market_id"] for market in markets] == ["m-tennis"]
    assert markets[0]["sport"] == "tennis"


def test_orderbook_universe_sorted_by_volume_then_liquidity_before_clob(tmp_path):
    from pm_sports.data.orderbook_store import prepare_markets_for_orderbooks

    cfg = replace(load_effective_config(), data_dir=tmp_path, data_collection_sports_only=True, data_collection_require_enable_order_book=True)
    markets = [
        {"market_id": "low", "sport": "football", "enable_order_book": True, "clobTokenIds": ["l"], "volume_24h": 1, "liquidity": 1},
        {"market_id": "high-liq", "sport": "football", "enable_order_book": True, "clobTokenIds": ["h"], "volume_24h": 10, "liquidity": 50},
        {"market_id": "high-vol", "sport": "football", "enable_order_book": True, "clobTokenIds": ["v"], "volume_24h": 20, "liquidity": 1},
        {"market_id": "no-book", "sport": "football", "enable_order_book": False, "clobTokenIds": ["n"], "volume_24h": 100, "liquidity": 100},
        {"market_id": "no-token", "sport": "football", "enable_order_book": True, "clobTokenIds": [], "volume_24h": 100, "liquidity": 100},
    ]

    prepared = prepare_markets_for_orderbooks(markets, cfg)

    assert [market["market_id"] for market in prepared] == ["high-vol", "high-liq", "low"]


def test_deprecated_clob_client_not_used_by_principal_cli():
    import inspect

    import pm_sports.clients.clob as legacy_clob
    import pm_sports.cli as cli_module

    cli_source = inspect.getsource(cli_module)
    assert "pm_sports.clients.polymarket_clob" in cli_source
    assert "pm_sports.clients.clob import" not in cli_source
    assert "DEPRECATED" in (legacy_clob.__doc__ or "")


def test_readme_documents_real_cli_commands_without_live_collect_markets_flag():
    readme = Path("README.md").read_text(encoding="utf-8")

    assert "python3 -m pm_sports.cli collect-markets" in readme
    assert "python3 -m pm_sports.cli collect-orderbooks" in readme
    assert "python3 -m pm_sports.cli market-quality" in readme
    assert "python3 -m pm_sports.cli real-data-smoke-test" in readme
    assert "collect-markets --live" not in readme
    assert "public/read-only market data" in readme
