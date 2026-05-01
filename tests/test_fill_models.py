import pytest

from pm_sports.execution.fill_models import FillReason, FillStatus, taker_fill
from pm_sports.schemas import OrderBookSnapshot, PriceLevel, Side


def test_taker_fill_buy_walks_asks():
    book = OrderBookSnapshot("m1", "yes", asks=[PriceLevel(0.50, 5), PriceLevel(0.51, 5)])
    fill = taker_fill(book, Side.BUY, 8, limit_price=0.51)
    assert fill.filled_quantity == 8
    assert fill.notional == pytest.approx(5 * 0.50 + 3 * 0.51)


def test_taker_fill_sell_walks_bids():
    book = OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 5), PriceLevel(0.48, 5)])
    fill = taker_fill(book, Side.SELL, 8, limit_price=0.48)
    assert fill.filled_quantity == 8
    assert fill.average_price == pytest.approx((5 * 0.49 + 3 * 0.48) / 8)


def test_taker_fill_reports_partial_fill_when_depth_is_insufficient():
    book = OrderBookSnapshot("m1", "yes", asks=[PriceLevel(0.50, 4)])

    fill = taker_fill(book, Side.BUY, 10, limit_price=0.50)

    assert fill.requested_size == 10
    assert fill.filled_size == 4
    assert fill.unfilled_size == 6
    assert fill.filled_quantity == 4
    assert fill.status == FillStatus.PARTIAL
    assert fill.reason == FillReason.PARTIAL_FILL_DEPTH_LIMIT


def test_taker_fill_can_reject_partial_when_config_disallows_it():
    book = OrderBookSnapshot("m1", "yes", asks=[PriceLevel(0.50, 4)])

    fill = taker_fill(book, Side.BUY, 10, limit_price=0.50, allow_partial_fills=False)

    assert fill.filled_size == 0
    assert fill.unfilled_size == 10
    assert fill.status == FillStatus.UNFILLED
    assert fill.reason == FillReason.PARTIAL_FILL_DEPTH_LIMIT
