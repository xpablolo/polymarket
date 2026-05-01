import pytest

from pm_sports.execution.fees import fee_amount
from pm_sports.execution.fill_models import taker_fill
from pm_sports.execution.paper_broker import PaperBroker
from pm_sports.execution.risk import RiskLimits
from pm_sports.schemas import OrderBookSnapshot, OrderRequest, PriceLevel, Side


def book():
    return OrderBookSnapshot(
        market_id="m1",
        token_id="yes",
        bids=[PriceLevel(0.48, 10), PriceLevel(0.47, 10)],
        asks=[PriceLevel(0.50, 5), PriceLevel(0.51, 10)],
    )


def test_fee_amount():
    assert fee_amount(100, 0.01) == 1
    assert fee_amount(100, 0.01, maximum=0.50) == 0.50
    with pytest.raises(ValueError):
        fee_amount(-1, 0.01)


def test_taker_fill_buy_walks_asks():
    fill = taker_fill(book(), Side.BUY, 8, limit_price=0.51)
    assert fill.filled_quantity == 8
    assert fill.notional == pytest.approx(5 * 0.50 + 3 * 0.51)
    assert fill.average_price == pytest.approx(fill.notional / 8)


def test_taker_fill_respects_limit():
    fill = taker_fill(book(), Side.BUY, 8, limit_price=0.50)
    assert fill.filled_quantity == 5


def test_broker_cash_positions_and_no_negative_cash():
    broker = PaperBroker(starting_cash=10, fee_rate=0.0, risk_limits=RiskLimits(max_order_notional=10, max_position_notional=10))
    trade = broker.submit_order(OrderRequest("m1", "yes", Side.BUY, 10, limit_price=0.51), book())
    assert trade is not None
    assert broker.positions["yes"].quantity == 10
    assert broker.cash >= 0
    with pytest.raises(ValueError):
        broker.submit_order(OrderRequest("m1", "yes", Side.BUY, 100, limit_price=0.51), book())


def test_broker_blocks_short_sells():
    broker = PaperBroker(starting_cash=100)
    with pytest.raises(ValueError):
        broker.submit_order(OrderRequest("m1", "yes", Side.SELL, 1, limit_price=0.48), book())
