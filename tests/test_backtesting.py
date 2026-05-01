from pm_sports.backtesting.engine import BacktestEngine
from pm_sports.execution.paper_broker import PaperBroker
from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, PriceLevel
from pm_sports.strategies.external_fair_value import ExternalFairValueStrategy


def test_backtest_smoke_runs_with_mocks():
    books = [
        OrderBookSnapshot("m1", "home", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)]),
        OrderBookSnapshot("m1", "away", bids=[PriceLevel(0.45, 100)], asks=[PriceLevel(0.47, 100)]),
    ]
    odds = [ExternalOddsSnapshot("e1", "mock", "soccer", "moneyline", {"home": 1.75, "away": 2.30})]
    result = BacktestEngine(PaperBroker(starting_cash=1000)).run(
        ExternalFairValueStrategy(edge_threshold=0.01, max_size=2),
        snapshots=[books, books],
        external_odds=odds,
    )
    assert result.metrics["trade_count"] >= 1
    assert len(result.equity_curve) == 3
