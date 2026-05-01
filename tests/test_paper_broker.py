import pytest

from pm_sports.execution.paper_broker import PaperBroker
from pm_sports.execution.risk import RiskLimits
from pm_sports.schemas import OrderBookSnapshot, OrderRequest, PriceLevel, Side


def _book():
    return OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 10)], asks=[PriceLevel(0.50, 10)])


def test_paper_broker_records_buy_and_equity():
    broker = PaperBroker(starting_cash=100, risk_limits=RiskLimits(max_order_notional=100, max_position_notional=100))
    trade = broker.submit_order(OrderRequest("m1", "yes", Side.BUY, 2, limit_price=0.50), _book())
    assert trade is not None
    assert broker.positions["yes"].quantity == 2
    assert broker.equity({"yes": 0.55}) > broker.cash


def test_paper_broker_blocks_short_by_default():
    broker = PaperBroker(starting_cash=100)
    with pytest.raises(ValueError):
        broker.submit_order(OrderRequest("m1", "yes", Side.SELL, 1, limit_price=0.49), _book())
