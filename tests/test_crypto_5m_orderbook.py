from __future__ import annotations

import pytest

from pm_sports.research.crypto_5m.orderbook import OrderBookError, fetch_market_snapshot, normalize_orderbook
from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow


def book(token="UP", bids=None, asks=None):
    return {"asset_id": token, "market": "0xcond", "bids": bids or [], "asks": asks or []}


class FakeBookClient:
    def __init__(self, books):
        self.books = books

    def get_orderbook(self, token_id):
        return self.books[token_id]


def test_normalizes_sorted_best_bid_ask_mid_spread_and_sizes():
    normalized = normalize_orderbook(book(bids=[{"price": "0.40", "size": "10"}, {"price": "0.45", "size": "2"}], asks=[{"price": "0.55", "size": "3"}, {"price": "0.50", "size": "4"}]), expected_token_id="UP")
    assert normalized.best_bid == 0.45
    assert normalized.best_ask == 0.50
    assert normalized.mid == pytest.approx(0.475)
    assert normalized.spread == pytest.approx(0.05)
    assert normalized.top_bid_size == 2
    assert normalized.top_ask_size == 4


def test_empty_book_is_clean_warning_not_exception():
    normalized = normalize_orderbook(book(), expected_token_id="UP")
    assert normalized.best_bid is None
    assert normalized.best_ask is None
    assert "empty or one-sided book" in normalized.warnings


def test_validates_price_bounds_crossing_and_token_match():
    with pytest.raises(OrderBookError, match="out of \[0,1\]"):
        normalize_orderbook(book(bids=[{"price": "1.10", "size": "1"}], asks=[]), expected_token_id="UP")
    with pytest.raises(OrderBookError, match="crossed"):
        normalize_orderbook(book(bids=[{"price": "0.60", "size": "1"}], asks=[{"price": "0.50", "size": "1"}]), expected_token_id="UP")
    with pytest.raises(OrderBookError, match="mismatch"):
        normalize_orderbook(book(token="OTHER"), expected_token_id="UP")


def test_fetch_market_snapshot_fetches_both_and_warns_synthetic_sum():
    window = BTC5MMarketWindow("event", "market", "0xcond", 1000, 1300, up_token_id="UP", down_token_id="DOWN")
    client = FakeBookClient({
        "UP": book("UP", bids=[{"price": "0.80", "size": "1"}], asks=[{"price": "0.82", "size": "1"}]),
        "DOWN": book("DOWN", bids=[{"price": "0.50", "size": "1"}], asks=[{"price": "0.52", "size": "1"}]),
    })
    snapshot = fetch_market_snapshot(window, client=client, ts_ms=1_000_000)
    assert snapshot.up.mid == pytest.approx(0.81)
    assert snapshot.down.mid == pytest.approx(0.51)
    assert snapshot.synthetic_mid_sum == pytest.approx(1.32)
    assert any("outside" in warning for warning in snapshot.warnings)
