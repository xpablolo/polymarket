from pm_sports.schemas import OrderBookSnapshot, PriceLevel
from pm_sports.strategies.no_arbitrage import NoArbitrageScanner


def test_no_arbitrage_buy_basket_edge_is_stable():
    books = [
        OrderBookSnapshot("m1", "home", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)]),
        OrderBookSnapshot("m1", "away", bids=[PriceLevel(0.45, 100)], asks=[PriceLevel(0.47, 100)]),
    ]
    assert NoArbitrageScanner().scan(books) == {"type": "buy_basket", "edge": 0.03}
