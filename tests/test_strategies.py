from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, PriceLevel, Side
from pm_sports.strategies.base import StrategyContext
from pm_sports.strategies.external_fair_value import ExternalFairValueStrategy
from pm_sports.strategies.no_arbitrage import NoArbitrageScanner


def books_for_two_way():
    return [
        OrderBookSnapshot("m1", "home", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)]),
        OrderBookSnapshot("m1", "away", bids=[PriceLevel(0.45, 100)], asks=[PriceLevel(0.47, 100)]),
    ]


def test_external_fair_value_generates_buy_signal():
    odds = [ExternalOddsSnapshot("e1", "mock", "soccer", "moneyline", {"home": 1.75, "away": 2.30})]
    strategy = ExternalFairValueStrategy(edge_threshold=0.01, max_size=3)
    signals = strategy.generate_signals(StrategyContext(orderbooks=books_for_two_way(), external_odds=odds, bankroll=1000))
    assert any(signal.token_id == "home" and signal.side == Side.BUY for signal in signals)
    assert all(signal.size <= 3 for signal in signals)


def test_no_arbitrage_scanner_buy_basket():
    books = books_for_two_way()
    opportunity = NoArbitrageScanner().scan(books)
    assert opportunity == {"type": "buy_basket", "edge": 0.03}
