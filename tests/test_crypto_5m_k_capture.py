from __future__ import annotations

from pathlib import Path

from pm_sports.research.crypto_5m.k_capture import KCaptureManager
from pm_sports.research.crypto_5m.rtds import parse_price_ticks_from_message
from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, PriceTick
from pm_sports.research.crypto_5m.store import Crypto5MStore


def _window(slug: str = "btc-updown-5m-1000", start_ts: int = 1000) -> BTC5MMarketWindow:
    return BTC5MMarketWindow(
        event_slug=slug,
        market_slug=slug,
        condition_id="cond",
        start_ts=start_ts,
        end_ts=start_ts + 300,
        up_token_id="up",
        down_token_id="down",
    )


def test_rtds_parser_handles_milliseconds_and_seconds_timestamps() -> None:
    ms = {"topic": "crypto_prices_chainlink", "payload": {"symbol": "btc/usd", "timestamp": 1_758_000_000_123, "value": "67000.5"}}
    sec = {"topic": "crypto_prices_chainlink", "payload": {"symbol": "btc/usd", "timestamp": 1_758_000_000, "price": 67001}}
    assert parse_price_ticks_from_message(ms, received_ms=2_000)[0].timestamp_ms == 1_758_000_000_123
    assert parse_price_ticks_from_message(sec, received_ms=2_000)[0].timestamp_ms == 1_758_000_000_000


def test_k_manager_captures_first_tick_at_or_after_start_for_pretracked_window() -> None:
    window = _window(start_ts=1000)
    manager = KCaptureManager(observer_started_ms=990_000)
    manager.track_window(window, discovered_ms=990_000)
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 999_000, 99.0, received_ms=999_100))
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 1000_000, 100.0, received_ms=1000_100))
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 1001_000, 101.0, received_ms=1001_100))
    diag = manager.diagnostic_for_window(window, now_ms=1002_000)
    assert diag.valid_k is True
    assert diag.k_status == "valid_k"
    assert diag.price_to_beat == 100.0
    assert diag.k_source_ts_ms == 1000_000


def test_k_manager_does_not_fake_late_current_window_k() -> None:
    window = _window(start_ts=1000)
    manager = KCaptureManager(observer_started_ms=1001_000)
    manager.track_window(window, discovered_ms=1001_000)
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 1002_000, 100.0, received_ms=1002_100))
    diag = manager.diagnostic_for_window(window, now_ms=1003_000)
    assert diag.valid_k is False
    assert diag.k_status == "late_discovery"
    assert diag.missing_open_tick is True
    assert diag.price_to_beat is None


def test_k_manager_tracks_next_window_before_start_and_captures_open() -> None:
    manager = KCaptureManager(observer_started_ms=990_000)
    manager.track_next_window_start(1300, end_ts=1600, now_ms=990_000)
    future = _window("btc-updown-5m-1300", start_ts=1300)
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 1299_000, 99.0, received_ms=1299_100))
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 1300_000, 100.0, received_ms=1300_100))
    manager.track_window(future, discovered_ms=1301_000)
    diag = manager.diagnostic_for_window(future, now_ms=1302_000)
    assert diag.valid_k is True
    assert diag.late_discovery is False
    assert diag.price_to_beat == 100.0


def test_store_writes_k_diagnostics_and_rtds_sample_file(tmp_path: Path) -> None:
    store = Crypto5MStore(tmp_path)
    manager = KCaptureManager(observer_started_ms=990_000)
    window = _window(start_ts=1000)
    manager.track_window(window, discovered_ms=990_000)
    manager.ingest_tick(PriceTick("chainlink", "btc/usd", 1000_000, 100.0, received_ms=1000_100))
    store.write_k_diagnostics(manager.diagnostics_for_windows([window], now_ms=1001_000))
    assert (tmp_path / "k_diagnostics.csv").read_text().count("valid_k") >= 1
    assert (tmp_path / "rtds_ticks_sample.jsonl").exists()
