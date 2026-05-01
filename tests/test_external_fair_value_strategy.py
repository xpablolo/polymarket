from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, PriceLevel, Side
from pm_sports.strategies.base import StrategyContext
from pm_sports.strategies.external_fair_value import ExternalFairValueStrategy


def test_external_fair_value_strategy_buy_signal():
    books = [
        OrderBookSnapshot("m1", "home", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)]),
        OrderBookSnapshot("m1", "away", bids=[PriceLevel(0.45, 100)], asks=[PriceLevel(0.47, 100)]),
    ]
    odds = [ExternalOddsSnapshot("e1", "mock", "soccer", "moneyline", {"home": 1.75, "away": 2.30})]
    signals = ExternalFairValueStrategy(edge_threshold=0.01, max_size=3).generate_signals(
        StrategyContext(orderbooks=books, external_odds=odds, bankroll=1000)
    )
    assert any(signal.token_id == "home" and signal.side == Side.BUY for signal in signals)
