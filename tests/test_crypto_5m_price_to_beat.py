from __future__ import annotations

import math

import pytest

from pm_sports.research.crypto_5m.price_to_beat import PriceToBeatTracker, price_tick_from_message
from pm_sports.research.crypto_5m.rtds import RTDSLatestPrices, btc_rtds_subscription_payload
from pm_sports.research.crypto_5m.schemas import PriceTick


def chainlink(ts, value):
    return {"topic": "crypto_prices_chainlink", "type": "update", "timestamp": ts, "payload": {"symbol": "btc/usd", "timestamp": ts, "value": value}}


def test_captures_first_chainlink_tick_at_or_after_window_start_as_k_and_distance():
    tracker = PriceToBeatTracker(window_start_ms=1000, observer_started_ms=900, frontend_price_to_beat=99.0)
    tracker.ingest_tick(chainlink(999, 98.0))
    assert tracker.state.k_price is None
    tracker.ingest_tick(chainlink(1000, 100.0))
    assert tracker.state.k_price == 100.0
    assert tracker.state.k_timestamp_ms == 1000
    assert tracker.state.frontend_diff == 1.0
    tracker.ingest_tick(chainlink(1100, 101.0))
    assert tracker.state.k_price == 100.0
    assert tracker.state.btc_distance_bps == pytest.approx(10000 * math.log(101 / 100))


def test_late_observer_marks_missing_open_tick_and_does_not_fake_k():
    tracker = PriceToBeatTracker(window_start_ms=1000, observer_started_ms=1001)
    tracker.ingest_tick(chainlink(1002, 100.0))
    assert tracker.state.missing_open_tick is True
    assert tracker.state.k_price is None
    assert any("missing_open_tick" in warning for warning in tracker.state.warnings)


def test_ignores_binance_for_k_but_parses_source():
    message = {"topic": "crypto_prices", "payload": {"symbol": "btcusdt", "timestamp": 1000, "value": 100.0}}
    tick = price_tick_from_message(message)
    assert tick.source == "binance"
    tracker = PriceToBeatTracker(window_start_ms=1000, observer_started_ms=900)
    tracker.ingest_tick(message)
    assert tracker.state.k_price is None


def test_rtds_subscription_and_latest_warnings_interface_safe():
    payload = btc_rtds_subscription_payload()
    assert payload["action"] == "subscribe"
    assert any(sub["topic"] == "crypto_prices_chainlink" for sub in payload["subscriptions"])
    latest = RTDSLatestPrices()
    latest.update(PriceTick("chainlink", "btc/usd", 1000, 100.0), now_ms=1000)
    latest.update(PriceTick("chainlink", "btc/usd", 900, 99.0), now_ms=20_000)
    assert latest.chainlink_btc_usd.value == 99.0
    assert any("non-monotonic" in warning for warning in latest.warnings)
    assert any("stale" in warning for warning in latest.warnings)
