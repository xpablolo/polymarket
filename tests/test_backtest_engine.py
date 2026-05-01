from pm_sports.backtesting.engine import BacktestEngine
from pm_sports.execution.paper_broker import PaperBroker
from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, PriceLevel
from pm_sports.strategies.external_fair_value import ExternalFairValueStrategy


def test_backtest_engine_runs_with_mock_data():
    books = [
        OrderBookSnapshot("m1", "home", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)]),
        OrderBookSnapshot("m1", "away", bids=[PriceLevel(0.45, 100)], asks=[PriceLevel(0.47, 100)]),
    ]
    odds = [ExternalOddsSnapshot("e1", "mock", "soccer", "moneyline", {"home": 1.75, "away": 2.30})]
    result = BacktestEngine(PaperBroker(starting_cash=1000)).run(
        ExternalFairValueStrategy(edge_threshold=0.01, max_size=2), [books, books], odds
    )
    assert result.metrics["trade_count"] >= 1
    assert len(result.equity_curve) == 3

import pytest

from pm_sports.backtesting.models import BacktestRejectReason
from pm_sports.schemas import Side, Signal
from pm_sports.strategies.base import StrategyContext


class FixedSignalStrategy:
    name = "fixed_signal"

    def __init__(self, signal: Signal) -> None:
        self.signal = signal

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        return [self.signal]


class BrokenStrategy:
    name = "broken"

    def generate_signals(self, context: StrategyContext) -> list[Signal]:
        raise RuntimeError("boom from strategy")


def _signal(*, size: float = 2.0, price: float = 0.50, edge: float = 0.05) -> Signal:
    return Signal(
        market_id="m1",
        token_id="yes",
        side=Side.BUY,
        fair_probability=0.60,
        market_price=price,
        edge=edge,
        size=size,
        confidence=0.7,
        reason="test signal",
        strategy="fixed_signal",
    )


def test_backtest_valid_signal_generates_trade():
    books = [OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)])]
    result = BacktestEngine(PaperBroker(starting_cash=1000)).run(FixedSignalStrategy(_signal()), [books])

    assert len(result.trades) == 1
    assert result.trades[0].token_id == "yes"
    assert result.rejections == []
    assert result.errors == []
    assert result.metrics["total_signals"] == 1
    assert result.metrics["fill_rate"] == pytest.approx(1.0)


def test_backtest_signal_without_cash_generates_rejection_not_error():
    books = [OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)])]
    result = BacktestEngine(PaperBroker(starting_cash=1)).run(FixedSignalStrategy(_signal(size=10)), [books])

    assert result.trades == []
    assert len(result.rejections) == 1
    assert result.rejections[0].reason == BacktestRejectReason.INSUFFICIENT_CASH
    assert result.errors == []
    assert result.metrics["rejections_by_reason"] == {"INSUFFICIENT_CASH": 1}


def test_backtest_signal_with_too_wide_spread_generates_rejection():
    books = [OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.10, 100)], asks=[PriceLevel(0.80, 100)])]
    result = BacktestEngine(PaperBroker(starting_cash=1000), max_spread=0.10).run(
        FixedSignalStrategy(_signal(price=0.80)),
        [books],
    )

    assert result.trades == []
    assert len(result.rejections) == 1
    assert result.rejections[0].reason == BacktestRejectReason.SPREAD_TOO_WIDE
    assert result.errors == []


def test_backtest_unexpected_strategy_bug_raises_in_strict_mode():
    with pytest.raises(RuntimeError, match="boom from strategy"):
        BacktestEngine(PaperBroker(starting_cash=1000)).run(BrokenStrategy(), [[]], strict=True)


def test_backtest_unexpected_strategy_bug_is_recorded_when_not_strict():
    result = BacktestEngine(PaperBroker(starting_cash=1000)).run(BrokenStrategy(), [[]], strict=False)

    assert result.trades == []
    assert result.rejections == []
    assert len(result.errors) == 1
    assert result.errors[0].error_type == "RuntimeError"
    assert result.metrics["errors_by_type"] == {"RuntimeError": 1}


def test_backtest_partial_fill_is_recorded_in_trade_metadata_and_metrics():
    books = [OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 3)])]
    result = BacktestEngine(PaperBroker(starting_cash=1000)).run(FixedSignalStrategy(_signal(size=10)), [books])

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.quantity == 3
    assert trade.metadata["fill_status"] == "PARTIAL"
    assert trade.metadata["fill_reason"] == "PARTIAL_FILL_DEPTH_LIMIT"
    assert trade.metadata["requested_size"] == 10
    assert trade.metadata["unfilled_size"] == 7
    assert result.metrics["partial_fills_count"] == 1
    assert result.metrics["total_requested_notional"] == pytest.approx(5.0)
    assert result.metrics["total_filled_notional"] == pytest.approx(1.5)
    assert result.metrics["unfilled_notional"] == pytest.approx(3.5)


def test_backtest_zero_depth_generates_rejection():
    books = [OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 0)])]
    result = BacktestEngine(PaperBroker(starting_cash=1000)).run(FixedSignalStrategy(_signal()), [books])

    assert result.trades == []
    assert len(result.rejections) == 1
    assert result.rejections[0].reason == BacktestRejectReason.ZERO_DEPTH
    assert result.errors == []


def test_backtest_report_metrics_include_config_and_depth_fields():
    books = [OrderBookSnapshot("m1", "yes", bids=[PriceLevel(0.49, 100)], asks=[PriceLevel(0.50, 100)])]
    engine = BacktestEngine(
        PaperBroker(starting_cash=1000),
        max_spread=0.10,
        min_edge=0.01,
        effective_config={"config_hash": "abc123", "initial_cash": 1000.0},
        config_hash="abc123",
    )
    result = engine.run(FixedSignalStrategy(_signal()), [books], strict=False)

    assert result.config_hash == "abc123"
    assert result.strict is False
    assert result.metrics["config_hash"] == "abc123"
    assert result.metrics["strict_backtest"] is False
    assert result.metrics["initial_cash"] == 1000
    assert "total_requested_notional" in result.metrics
