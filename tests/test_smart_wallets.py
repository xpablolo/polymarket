from __future__ import annotations

import csv
import io
from pathlib import Path
from urllib.error import HTTPError

import pytest
import pm_sports.cli as cli
import pm_sports.research.smart_wallets.client as smart_wallet_client_module
from pm_sports.research.smart_wallets.client import SmartWalletDataClient, SmartWalletDataError
from pm_sports.research.smart_wallets.collector import SmartWalletMarketDataset
from pm_sports.research.smart_wallets.collector import collect_market_smart_wallets
from pm_sports.research.smart_wallets.profiles import build_wallet_profiles
from pm_sports.research.smart_wallets.reports import write_smart_wallet_report
from pm_sports.research.smart_wallets.schemas import (
    MarketPosition,
    WalletTrade,
    parse_market_positions_response,
    parse_trades_response,
)


CONDITION_ID = "0xabc123"


def test_parsing_market_positions_response_two_tokens_outcomes():
    payload = {
        "data": [
            {
                "token": "token_yes",
                "proxyWallet": "0xwallet1",
                "name": "Alpha",
                "verified": True,
                "asset": "token_yes",
                "conditionId": CONDITION_ID,
                "avgPrice": "0.42",
                "size": "10",
                "currPrice": "0.55",
                "currentValue": "5.5",
                "cashPnl": "1.3",
                "totalBought": "4.2",
                "realizedPnl": "0.4",
                "totalPnl": "1.7",
                "outcome": "Yes",
                "outcomeIndex": 0,
            },
            {
                "token_id": "token_no",
                "proxy_wallet": "0xwallet2",
                "condition_id": CONDITION_ID,
                "avg_price": None,
                "size": 4,
                "curr_price": "0.45",
                "current_value": 1.8,
                "cash_pnl": None,
                "realized_pnl": "bad-number",
                "total_pnl": "0.2",
                "outcome": "No",
                "outcome_index": "1",
            },
        ]
    }

    positions = parse_market_positions_response(payload)

    assert len(positions) == 2
    assert positions[0].proxy_wallet == "0xwallet1"
    assert positions[0].avg_price == pytest.approx(0.42)
    assert positions[0].outcome == "Yes"
    assert positions[1].token == "token_no"
    assert positions[1].outcome_index == 1
    assert positions[1].realized_pnl == 0.0


def test_parsing_trades_response_and_client_params_without_network():
    calls: list[tuple[str, dict]] = []

    class StubClient(SmartWalletDataClient):
        def _get_json(self, path, params=None):  # type: ignore[override]
            calls.append((path, params or {}))
            return {
                "trades": [
                    {
                        "proxyWallet": "0xwallet1",
                        "side": "buy",
                        "asset": "token_yes",
                        "conditionId": CONDITION_ID,
                        "size": "6",
                        "price": "0.50",
                        "timestamp": "2026-05-04T10:00:00Z",
                        "title": "Team A vs Team B",
                        "slug": "team-a-team-b",
                        "eventSlug": "event-slug",
                        "outcome": "Yes",
                        "outcomeIndex": "0",
                        "name": "Alpha",
                        "pseudonym": "alpha-pseudo",
                        "transactionHash": "0xtx",
                    }
                ]
            }

    client = StubClient()
    trades = client.get_trades(condition_id=CONDITION_ID, proxy_wallet="0xwallet1", side="buy", taker_only=True, limit=10)

    assert calls == [
        (
            "/trades",
            {
                "market": CONDITION_ID,
                "user": "0xwallet1",
                "limit": 10,
                "offset": 0,
                "takerOnly": "true",
                "side": "BUY",
            },
        )
    ]
    assert trades[0].side == "BUY"
    assert trades[0].price == pytest.approx(0.50)
    assert trades[0].transaction_hash == "0xtx"

    parsed = parse_trades_response({"data": [{"side": None, "size": None, "price": "bad"}]})
    assert parsed[0].side == ""
    assert parsed[0].size == 0.0
    assert parsed[0].price == 0.0


def test_client_http_errors_include_bounded_get_diagnostics(monkeypatch: pytest.MonkeyPatch):
    body = ("x" * 650).encode("utf-8")

    def fake_urlopen(request, timeout):  # noqa: ANN001 - test double mirrors urllib
        raise HTTPError(request.full_url, 400, "Bad Request", hdrs={}, fp=io.BytesIO(body))

    monkeypatch.setattr(smart_wallet_client_module, "urlopen", fake_urlopen)
    client = SmartWalletDataClient(base_url="https://example.test")

    with pytest.raises(SmartWalletDataError) as exc_info:
        client.get_trades_payload(condition_id=CONDITION_ID, limit=10, offset=20)

    exc = exc_info.value
    assert exc.endpoint == "/trades"
    assert exc.status_code == 400
    assert exc.offset == 20
    assert exc.limit == 10
    assert exc.params["market"] == CONDITION_ID
    assert len(exc.response_body_truncated) == 500
    assert "endpoint=/trades" in str(exc)
    assert "status_code=400" in str(exc)
    assert "offset=20" in str(exc)
    assert "limit=10" in str(exc)


def test_profile_computation_vwap_counts_and_volume():
    positions = [
        MarketPosition(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, size=8, current_value=5.2, realized_pnl=1.0, total_pnl=2.0, cash_pnl=0.5, outcome="Yes")
    ]
    trades = [
        WalletTrade(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, side="BUY", size=4, price=0.40, timestamp="2026-05-04T10:00:00Z", outcome="Yes"),
        WalletTrade(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, side="BUY", size=6, price=0.50, timestamp="2026-05-04T11:00:00Z", outcome="Yes"),
        WalletTrade(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, side="SELL", size=2, price=0.70, timestamp="2026-05-04T12:00:00Z", outcome="Yes"),
    ]

    profile = build_wallet_profiles(positions, trades)[0]

    assert profile.n_trades == 3
    assert profile.buy_trades == 2
    assert profile.sell_trades == 1
    assert profile.total_buy_size == pytest.approx(10)
    assert profile.total_sell_size == pytest.approx(2)
    assert profile.gross_volume == pytest.approx(4 * 0.40 + 6 * 0.50 + 2 * 0.70)
    assert profile.avg_trade_size == pytest.approx(4)
    assert profile.vwap_buy == pytest.approx((4 * 0.40 + 6 * 0.50) / 10)
    assert profile.vwap_sell == pytest.approx(0.70)
    assert profile.first_trade_ts == "2026-05-04T10:00:00Z"
    assert profile.last_trade_ts == "2026-05-04T12:00:00Z"


def test_warning_generation_for_low_sample_no_trades_and_unrealized_dominated():
    positions = [
        MarketPosition(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, size=100, current_value=90, realized_pnl=0.0, total_pnl=20.0, cash_pnl=20.0, outcome="Yes"),
        MarketPosition(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, size=1, current_value=1, realized_pnl=0.0, total_pnl=0.0, cash_pnl=0.0, outcome="No"),
    ]

    profile = build_wallet_profiles(positions, [])[0]

    assert "NO_TRADES_FOUND" in profile.sample_warning
    assert "LOW_SAMPLE" in profile.sample_warning
    assert "CONCENTRATED_POSITION" in profile.concentration_warning
    assert "UNREALIZED_DOMINATED" in profile.concentration_warning


def test_report_files_created_in_tmp_path(tmp_path: Path):
    positions = [MarketPosition(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, size=10, current_value=6, total_pnl=2, realized_pnl=1, outcome="Yes")]
    trades = [WalletTrade(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, side="BUY", size=10, price=0.4, timestamp="2026-05-04T10:00:00Z", outcome="Yes")]
    profiles = build_wallet_profiles(positions, trades)

    report = write_smart_wallet_report(CONDITION_ID, positions, trades, profiles, tmp_path)

    assert report == tmp_path / "smart_wallet_report.md"
    assert (tmp_path / "smart_wallet_positions.csv").exists()
    assert (tmp_path / "smart_wallet_trades.csv").exists()
    assert (tmp_path / "smart_wallet_profiles.csv").exists()
    assert "Suggested next research" in report.read_text(encoding="utf-8")
    with (tmp_path / "smart_wallet_profiles.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["proxy_wallet"] == "0xwallet1"
    assert (tmp_path / "smart_wallet_collection_metadata.json").exists()


def test_collector_caps_top_wallets_without_large_scan_and_records_metadata():
    class StubClient(SmartWalletDataClient):
        def get_market_positions_payload(self, *args, **kwargs):  # type: ignore[override]
            assert kwargs["limit"] == 500
            return {
                "data": [
                    {
                        "proxyWallet": f"0xwallet{i:03d}",
                        "conditionId": CONDITION_ID,
                        "asset": f"token{i:03d}",
                        "totalPnl": str(100 - i),
                    }
                    for i in range(60)
                ]
            }

    dataset = collect_market_smart_wallets(CONDITION_ID, top_wallets=60, include_trades=False, client=StubClient())

    assert len(dataset.selected_proxy_wallets) == 50
    assert dataset.meta["capped_by_safety"] is True
    assert dataset.meta["top_wallets_requested"] == 60
    assert dataset.meta["top_wallets_effective"] == 50
    assert dataset.meta["pages_fetched"] == 1
    assert dataset.meta["raw_positions_count"] == 60


def test_collector_paginates_positions_and_dedupes_trades(tmp_path: Path):
    calls: list[tuple[str, int, int, str | None]] = []

    class StubClient(SmartWalletDataClient):
        def get_market_positions_payload(self, condition_id, **kwargs):  # type: ignore[override]
            calls.append(("positions", kwargs["limit"], kwargs["offset"], None))
            offset = kwargs["offset"]
            rows = [
                {"proxyWallet": "0xwallet1", "conditionId": condition_id, "asset": "token_yes", "outcome": "Yes"},
                {"proxyWallet": "0xwallet1", "conditionId": condition_id, "asset": "token_no", "outcome": "No"},
                {"proxyWallet": "0xwallet2", "conditionId": condition_id, "asset": "token_yes", "outcome": "Yes"},
            ]
            if offset >= 3:
                rows = [
                    {"proxyWallet": "0xwallet3", "conditionId": condition_id, "asset": "token_yes", "outcome": "Yes"},
                    {"proxyWallet": "0xwallet4", "conditionId": condition_id, "asset": "token_yes", "outcome": "Yes"},
                ]
            return {"data": rows}

        def get_trades_payload(self, condition_id=None, proxy_wallet=None, **kwargs):  # type: ignore[override]
            calls.append(("trades", kwargs["limit"], kwargs["offset"], proxy_wallet))
            return {
                "data": [
                    {
                        "proxyWallet": proxy_wallet,
                        "conditionId": condition_id,
                        "asset": "token_yes",
                        "side": "BUY",
                        "price": "0.50",
                        "size": "1",
                        "timestamp": "2026-05-04T10:00:00Z",
                        "transactionHash": "same-tx",
                    },
                    {
                        "proxyWallet": proxy_wallet,
                        "conditionId": condition_id,
                        "asset": "token_yes",
                        "side": "BUY",
                        "price": "0.50",
                        "size": "1",
                        "timestamp": "2026-05-04T10:00:00Z",
                        "transactionHash": "same-tx",
                    },
                ]
            }

    dataset = collect_market_smart_wallets(
        CONDITION_ID,
        top_wallets=4,
        max_position_pages=2,
        position_page_size=3,
        trade_page_size=2,
        max_trades_per_wallet=2,
        include_trades=True,
        client=StubClient(),
        use_cache=True,
        cache_dir=tmp_path / "cache",
    )

    assert dataset.selected_proxy_wallets == ["0xwallet1", "0xwallet2", "0xwallet3", "0xwallet4"]
    assert len(dataset.positions) == 5
    assert len(dataset.trades) == 4
    assert dataset.meta["duplicate_trades_skipped"] == 4
    assert dataset.meta["pages_fetched"] == 2
    assert dataset.meta["cache"]["writes"] >= 2
    assert any(path.name.startswith("v1_market_positions_") for path in (tmp_path / "cache").iterdir())


def test_cli_command_runs_with_monkeypatched_collector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    positions = [MarketPosition(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, size=10, current_value=6, total_pnl=2, realized_pnl=1, outcome="Yes")]
    trades = [WalletTrade(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, side="BUY", size=10, price=0.4, timestamp="2026-05-04T10:00:00Z", outcome="Yes")]

    def fake_collect_market_smart_wallets(**kwargs):
        assert kwargs["condition_id"] == CONDITION_ID
        assert kwargs["top_wallets"] == 1
        assert kwargs["sort_by"] == "TOTAL_PNL"
        assert kwargs["include_trades"] is True
        assert kwargs["taker_only"] is True
        return SmartWalletMarketDataset(condition_id=CONDITION_ID, positions=positions, trades=trades, selected_proxy_wallets=["0xwallet1"])

    monkeypatch.setattr(cli, "collect_market_smart_wallets", fake_collect_market_smart_wallets)
    monkeypatch.setattr(cli, "_utc_timestamp_for_path", lambda: "20260504T100000Z")

    exit_code = cli._fallback_main(
        [
            "smart-wallet-market",
            "--condition-id",
            CONDITION_ID,
            "--top-wallets",
            "1",
            "--sort-by",
            "TOTAL_PNL",
            "--include-trades",
            "--taker-only",
            "--output-dir",
            str(tmp_path),
        ]
    )
    output = capsys.readouterr().out

    assert exit_code == 0
    run_dir = tmp_path / "0xabc123_20260504T100000Z"
    assert "Smart wallet market research (read-only)" in output
    assert (run_dir / "smart_wallet_report.md").exists()
    assert (run_dir / "smart_wallet_profiles.csv").exists()


def test_grouped_market_positions_token_blocks_are_flattened():
    payload = [
        {
            "token": "parent_token_down",
            "positions": [
                {"proxyWallet": "0xwallet1", "conditionId": CONDITION_ID, "asset": "child_asset_1", "outcome": "Down", "totalPnl": "3.25"},
                {"proxyWallet": "0xwallet2", "conditionId": CONDITION_ID, "outcome": "Down", "totalPnl": "1.25"},
            ],
        }
    ]

    positions = parse_market_positions_response(payload)

    assert len(positions) == 2
    assert positions[0].proxy_wallet == "0xwallet1"
    assert positions[0].asset == "child_asset_1"
    assert positions[1].proxy_wallet == "0xwallet2"
    assert positions[1].token == "parent_token_down"


def test_flat_market_positions_response_still_parses():
    payload = [
        {"proxyWallet": "0xwallet1", "conditionId": CONDITION_ID, "asset": "token_yes", "totalPnl": "2.5"},
        {"proxy_wallet": "0xwallet2", "condition_id": CONDITION_ID, "asset": "token_no", "total_pnl": "1.5"},
    ]

    positions = parse_market_positions_response(payload)

    assert [position.proxy_wallet for position in positions] == ["0xwallet1", "0xwallet2"]
    assert positions[0].total_pnl == pytest.approx(2.5)
    assert positions[1].total_pnl == pytest.approx(1.5)


def test_data_wrapper_market_positions_response_parses():
    payload = {"data": [{"proxyWallet": "0xwallet1", "conditionId": CONDITION_ID, "asset": "token_yes"}]}

    positions = parse_market_positions_response(payload)

    assert len(positions) == 1
    assert positions[0].proxy_wallet == "0xwallet1"


def test_positions_wrapper_market_positions_response_parses():
    payload = {"positions": [{"proxyWallet": "0xwallet1", "conditionId": CONDITION_ID, "asset": "token_yes"}]}

    positions = parse_market_positions_response(payload)

    assert len(positions) == 1
    assert positions[0].proxy_wallet == "0xwallet1"


def test_market_position_camel_case_fields_populate_snake_case_model_fields():
    payload = [
        {
            "token": "token_yes",
            "proxyWallet": "0xwallet1",
            "conditionId": CONDITION_ID,
            "avgPrice": "0.41",
            "currPrice": "0.52",
            "currentValue": "12.3",
            "cashPnl": "1.1",
            "totalBought": "9.9",
            "realizedPnl": "0.7",
            "totalPnl": "1.8",
            "outcomeIndex": "1",
            "asset": "asset_yes",
        }
    ]

    position = parse_market_positions_response(payload)[0]

    assert position.proxy_wallet == "0xwallet1"
    assert position.condition_id == CONDITION_ID
    assert position.avg_price == pytest.approx(0.41)
    assert position.curr_price == pytest.approx(0.52)
    assert position.current_value == pytest.approx(12.3)
    assert position.cash_pnl == pytest.approx(1.1)
    assert position.total_bought == pytest.approx(9.9)
    assert position.realized_pnl == pytest.approx(0.7)
    assert position.total_pnl == pytest.approx(1.8)
    assert position.outcome_index == 1


def test_malformed_market_position_rows_are_skipped_and_counted_without_crashing():
    from pm_sports.research.smart_wallets.client import _parse_market_position_rows

    positions, diagnostics = _parse_market_position_rows(
        [
            {"proxyWallet": "0xwallet1", "conditionId": CONDITION_ID, "asset": "token_yes"},
            {"positions": "not-a-list"},
            "not-a-dict",
            {"proxyWallet": "", "conditionId": "", "asset": ""},
        ]
    )

    assert len(positions) == 1
    assert positions[0].proxy_wallet == "0xwallet1"
    assert diagnostics["normalized_position_rows_count"] == 4
    assert diagnostics["parsed_positions_count"] == 1
    assert diagnostics["position_parse_errors_count"] >= 3
    assert diagnostics["first_position_parse_error_sample"]


def test_wallet_trade_camel_case_fields_populate_snake_case_model_fields():
    payload = [
        {
            "proxyWallet": "0xwallet1",
            "conditionId": CONDITION_ID,
            "transactionHash": "0xtxhash",
            "eventSlug": "event-slug",
            "outcomeIndex": "0",
            "asset": "token_yes",
            "side": "buy",
            "price": "0.5",
            "size": "10",
        }
    ]

    trade = parse_trades_response(payload)[0]

    assert trade.proxy_wallet == "0xwallet1"
    assert trade.condition_id == CONDITION_ID
    assert trade.transaction_hash == "0xtxhash"
    assert trade.event_slug == "event-slug"
    assert trade.outcome_index == 0
    assert trade.side == "BUY"


def test_auto_wallet_source_falls_back_to_market_trades_when_positions_empty():
    calls: list[tuple[str, str | None, int, int]] = []

    class StubClient(SmartWalletDataClient):
        def get_market_positions_payload(self, condition_id, **kwargs):  # type: ignore[override]
            calls.append(("positions", None, kwargs["limit"], kwargs["offset"]))
            return {"data": []}

        def get_trades_payload(self, condition_id=None, proxy_wallet=None, **kwargs):  # type: ignore[override]
            calls.append(("trades", proxy_wallet, kwargs["limit"], kwargs["offset"]))
            assert proxy_wallet is None
            assert kwargs["taker_only"] is False
            return {
                "data": [
                    {"proxyWallet": "0xwA", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "10", "price": "0.40", "transactionHash": "0x1"},
                    {"proxyWallet": "0xwB", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "100", "price": "0.10", "transactionHash": "0x2"},
                    {"proxyWallet": "0xwA", "conditionId": condition_id, "asset": "token", "side": "SELL", "size": "5", "price": "0.50", "transactionHash": "0x3"},
                    {"proxyWallet": "0xwC", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "1", "price": "0.90", "transactionHash": "0x4"},
                ]
            }

    dataset = collect_market_smart_wallets(
        CONDITION_ID,
        top_wallets=2,
        include_trades=True,
        wallet_source="auto",
        max_position_pages=1,
        max_trade_pages_per_wallet=0,
        max_market_trade_pages=1,
        max_market_trades=10,
        client=StubClient(),
    )

    assert dataset.positions == []
    assert dataset.selected_proxy_wallets == ["0xwB", "0xwA"]
    assert [trade.proxy_wallet for trade in dataset.trades] == ["0xwA", "0xwB", "0xwA"]
    assert dataset.meta["wallet_source_requested"] == "auto"
    assert dataset.meta["wallet_source_effective"] == "trades"
    assert dataset.meta["market_trade_pages_fetched"] == 1
    assert dataset.meta["market_trades_discovered"] == 4
    assert dataset.meta["positions_empty_used_trades_fallback"] is True
    assert "POSITIONS_EMPTY_USED_TRADES_FALLBACK" in dataset.meta["warnings"]
    assert calls[0][0] == "positions"
    assert calls[1][0] == "trades"


def test_trades_wallet_source_discovers_wallets_without_positions():
    class StubClient(SmartWalletDataClient):
        def get_market_positions_payload(self, *args, **kwargs):  # type: ignore[override]
            raise AssertionError("positions endpoint should not be used in wallet_source=trades")

        def get_trades_payload(self, condition_id=None, proxy_wallet=None, **kwargs):  # type: ignore[override]
            assert proxy_wallet is None
            return {
                "data": [
                    {"proxyWallet": "0xwLow", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "1", "price": "0.20", "transactionHash": "0x1"},
                    {"proxyWallet": "0xwHigh", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "50", "price": "0.20", "transactionHash": "0x2"},
                ]
            }

    dataset = collect_market_smart_wallets(
        CONDITION_ID,
        top_wallets=1,
        include_trades=True,
        wallet_source="trades",
        max_trade_pages_per_wallet=0,
        max_market_trade_pages=1,
        max_market_trades=5,
        client=StubClient(),
    )

    assert dataset.positions == []
    assert dataset.selected_proxy_wallets == ["0xwHigh"]
    assert [trade.proxy_wallet for trade in dataset.trades] == ["0xwHigh"]
    assert dataset.meta["wallet_source_requested"] == "trades"
    assert dataset.meta["wallet_source_effective"] == "trades"
    assert dataset.meta["market_trades_discovered"] == 2
    assert dataset.meta["positions_empty_used_trades_fallback"] is False


def test_market_trade_pagination_stops_partially_after_later_http_error():
    class StubClient(SmartWalletDataClient):
        def get_market_positions_payload(self, *args, **kwargs):  # type: ignore[override]
            raise AssertionError("positions endpoint should not be used in wallet_source=trades")

        def get_trades_payload(self, condition_id=None, proxy_wallet=None, **kwargs):  # type: ignore[override]
            assert proxy_wallet is None
            if kwargs["offset"] == 0:
                return {
                    "data": [
                        {"proxyWallet": "0xwA", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "10", "price": "0.40", "transactionHash": "0x1"},
                        {"proxyWallet": "0xwB", "conditionId": condition_id, "asset": "token", "side": "BUY", "size": "9", "price": "0.40", "transactionHash": "0x2"},
                    ]
                }
            raise SmartWalletDataError(
                "boom",
                endpoint="/trades",
                status_code=400,
                response_body_truncated="bad offset",
                params={"market": condition_id, "limit": kwargs["limit"], "offset": kwargs["offset"]},
                offset=kwargs["offset"],
                limit=kwargs["limit"],
            )

    dataset = collect_market_smart_wallets(
        CONDITION_ID,
        top_wallets=2,
        include_trades=True,
        wallet_source="trades",
        trade_page_size=2,
        max_trade_pages_per_wallet=0,
        max_market_trade_pages=2,
        max_market_trades=10,
        client=StubClient(),
    )

    assert [trade.proxy_wallet for trade in dataset.trades] == ["0xwA", "0xwB"]
    assert dataset.meta["market_trade_pages_requested"] == 2
    assert dataset.meta["market_trade_pages_fetched"] == 1
    assert dataset.meta["market_trade_pages_failed"] == 1
    assert dataset.meta["market_trade_failed_page"] == 2
    assert dataset.meta["market_trade_failed_offset"] == 2
    assert dataset.meta["market_trade_failed_limit"] == 2
    assert dataset.meta["market_trade_failed_status_code"] == 400
    assert dataset.meta["market_trade_stop_reason"] == "http_error"
    assert dataset.meta["partial_market_trade_collection"] is True
    assert "MARKET_TRADES_PAGINATION_STOPPED_ON_HTTP_ERROR" in dataset.meta["warnings"]
    error_sample = dataset.meta["market_trade_http_error_sample"]
    assert error_sample["endpoint"] == "/trades"
    assert error_sample["status_code"] == 400
    assert error_sample["response_body_truncated"] == "bad offset"
    assert error_sample["params"]["offset"] == 2


def test_market_trade_pagination_first_page_http_error_fails_clearly():
    class StubClient(SmartWalletDataClient):
        def get_trades_payload(self, condition_id=None, proxy_wallet=None, **kwargs):  # type: ignore[override]
            raise SmartWalletDataError(
                "first page failed",
                endpoint="/trades",
                status_code=400,
                response_body_truncated="bad first page",
                params={"market": condition_id, "limit": kwargs["limit"], "offset": kwargs["offset"]},
                offset=kwargs["offset"],
                limit=kwargs["limit"],
            )

    with pytest.raises(SmartWalletDataError) as exc_info:
        collect_market_smart_wallets(
            CONDITION_ID,
            top_wallets=2,
            include_trades=True,
            wallet_source="trades",
            trade_page_size=2,
            max_trade_pages_per_wallet=0,
            max_market_trade_pages=2,
            max_market_trades=10,
            client=StubClient(),
        )

    assert exc_info.value.endpoint == "/trades"
    assert exc_info.value.status_code == 400
    assert exc_info.value.offset == 0
    assert exc_info.value.limit == 2
    assert "bad first page" in str(exc_info.value)


def test_cli_exposes_wallet_source_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    captured: dict[str, object] = {}
    positions = [MarketPosition(proxy_wallet="0xwallet1", condition_id=CONDITION_ID, asset="token", total_pnl=0.0)]

    def fake_collect_market_smart_wallets(**kwargs):
        captured.update(kwargs)
        return SmartWalletMarketDataset(
            condition_id=CONDITION_ID,
            positions=positions,
            trades=[],
            selected_proxy_wallets=["0xwallet1"],
            meta={
                "wallet_source_requested": kwargs["wallet_source"],
                "wallet_source_effective": kwargs["wallet_source"],
                "partial_market_trade_collection": True,
                "market_trade_pages_fetched": 1,
                "market_trade_http_error_sample": {"status_code": 400},
            },
        )

    monkeypatch.setattr(cli, "collect_market_smart_wallets", fake_collect_market_smart_wallets)
    monkeypatch.setattr(cli, "_utc_timestamp_for_path", lambda: "20260504T110000Z")

    exit_code = cli._fallback_main(
        [
            "smart-wallet-market",
            "--condition-id",
            CONDITION_ID,
            "--wallet-source",
            "trades",
            "--max-market-trade-pages",
            "2",
            "--max-market-trades",
            "7",
            "--top-wallets",
            "1",
            "--output-dir",
            str(tmp_path),
        ]
    )
    output = capsys.readouterr().out

    assert exit_code == 0
    assert captured["wallet_source"] == "trades"
    assert captured["max_market_trade_pages"] == 2
    assert captured["max_market_trades"] == 7
    assert "wallet_source_requested: trades" in output
    assert "Warning: market trade collection stopped early after 1 successful pages due to HTTP 400. Results are partial." in output
