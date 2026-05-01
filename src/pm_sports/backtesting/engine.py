"""Small but realistic backtesting loop over orderbook snapshots."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pm_sports.backtesting.metrics import max_drawdown, sharpe_like, total_return
from pm_sports.backtesting.models import BacktestError, BacktestRejectReason, BacktestRejection, BacktestResult
from pm_sports.execution.paper_broker import PaperBroker
from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, OrderRequest, PaperTrade, Side, Signal
from pm_sports.strategies.base import Strategy, StrategyContext


@dataclass(slots=True)
class BacktestEngine:
    broker: PaperBroker = field(default_factory=PaperBroker)
    max_spread: float | None = None
    min_edge: float | None = None
    min_liquidity: float | None = None
    effective_config: dict[str, Any] = field(default_factory=dict)
    config_hash: str | None = None

    def run(
        self,
        strategy: Strategy,
        snapshots: list[list[OrderBookSnapshot]],
        external_odds: list[ExternalOddsSnapshot] | None = None,
        *,
        strict: bool = True,
    ) -> BacktestResult:
        equity_curve = [self.broker.equity()]
        signals: list[Signal] = []
        rejections: list[BacktestRejection] = []
        errors: list[BacktestError] = []
        external_odds = external_odds or []

        for batch_index, batch in enumerate(snapshots):
            context = StrategyContext(orderbooks=batch, external_odds=external_odds, bankroll=self.broker.cash)
            try:
                batch_signals = list(strategy.generate_signals(context))
            except Exception as exc:
                self._record_error(
                    errors,
                    exc,
                    stage="strategy.generate_signals",
                    batch_index=batch_index,
                    strict=strict,
                )
                equity_curve.append(self.broker.equity(self._marks(batch)))
                continue

            for signal_index, signal in enumerate(batch_signals):
                try:
                    if not isinstance(signal, Signal):
                        raise TypeError(f"strategy returned {type(signal).__name__}, expected Signal")
                    signals.append(signal)
                    snapshot = next((book for book in batch if book.token_id == signal.token_id), None)
                    if snapshot is None:
                        rejections.append(
                            self._rejection(
                                BacktestRejectReason.DATA_MISSING,
                                "no orderbook snapshot for signal token_id",
                                "pre_trade.data",
                                batch_index,
                                signal_index,
                                signal,
                            )
                        )
                        continue

                    pre_trade_rejection = self._pre_trade_rejection(snapshot, signal, batch_index, signal_index)
                    if pre_trade_rejection is not None:
                        rejections.append(pre_trade_rejection)
                        continue

                    request = self._order_request(signal)
                    try:
                        trade = self.broker.submit_order(request, snapshot)
                    except ValueError as exc:
                        rejections.append(
                            self._rejection(
                                self._reason_from_broker_value_error(exc),
                                str(exc),
                                "broker.submit_order",
                                batch_index,
                                signal_index,
                                signal,
                                request,
                            )
                        )
                        continue
                    except Exception as exc:
                        self._record_error(
                            errors,
                            exc,
                            stage="broker.submit_order",
                            batch_index=batch_index,
                            signal_index=signal_index,
                            market_id=signal.market_id,
                            token_id=signal.token_id,
                            strict=strict,
                        )
                        continue

                    if trade is None:
                        rejections.append(
                            self._rejection(
                                BacktestRejectReason.FILL_NOT_POSSIBLE,
                                "broker returned no fill for signal",
                                "broker.submit_order",
                                batch_index,
                                signal_index,
                                signal,
                                request,
                            )
                        )
                except Exception as exc:
                    self._record_error(
                        errors,
                        exc,
                        stage="signal_processing",
                        batch_index=batch_index,
                        signal_index=signal_index,
                        market_id=getattr(signal, "market_id", None),
                        token_id=getattr(signal, "token_id", None),
                        strict=strict,
                    )
                    continue
            equity_curve.append(self.broker.equity(self._marks(batch)))

        trades = list(self.broker.trades)
        return BacktestResult(
            trades=trades,
            signals=signals,
            rejections=rejections,
            errors=errors,
            equity_curve=equity_curve,
            metrics=self._metrics(equity_curve, trades, signals, rejections, errors, strict),
            effective_config=dict(self.effective_config),
            config_hash=self.config_hash,
            strict=strict,
        )

    def _pre_trade_rejection(
        self,
        snapshot: OrderBookSnapshot,
        signal: Signal,
        batch_index: int,
        signal_index: int,
    ) -> BacktestRejection | None:
        if signal.market_price <= 0 or signal.market_price > 1:
            return self._rejection(
                BacktestRejectReason.INVALID_PRICE,
                f"invalid market_price={signal.market_price}",
                "pre_trade.validation",
                batch_index,
                signal_index,
                signal,
            )
        if self.min_edge is not None and signal.edge < self.min_edge:
            return self._rejection(
                BacktestRejectReason.EDGE_TOO_SMALL,
                f"edge={signal.edge:.6f} below min_edge={self.min_edge:.6f}",
                "pre_trade.validation",
                batch_index,
                signal_index,
                signal,
            )

        side_levels = snapshot.asks if signal.side == Side.BUY else snapshot.bids
        if not side_levels:
            return self._rejection(
                BacktestRejectReason.NO_BID_ASK,
                f"no {'ask' if signal.side == Side.BUY else 'bid'} levels available",
                "pre_trade.liquidity",
                batch_index,
                signal_index,
                signal,
            )
        visible_size = sum(max(level.size, 0.0) for level in side_levels)
        if visible_size <= 0:
            return self._rejection(
                BacktestRejectReason.ZERO_DEPTH,
                "orderbook side has zero visible depth",
                "pre_trade.liquidity",
                batch_index,
                signal_index,
                signal,
            )
        visible_notional = sum(max(level.size, 0.0) * max(level.price, 0.0) for level in side_levels)
        if self.min_liquidity is not None and visible_notional < self.min_liquidity:
            return self._rejection(
                BacktestRejectReason.FILL_NOT_POSSIBLE,
                f"visible_notional={visible_notional:.6f} below min_liquidity={self.min_liquidity:.6f}",
                "pre_trade.liquidity",
                batch_index,
                signal_index,
                signal,
            )
        if self.max_spread is not None and snapshot.best_bid is not None and snapshot.best_ask is not None:
            spread = snapshot.best_ask - snapshot.best_bid
            if spread > self.max_spread:
                return self._rejection(
                    BacktestRejectReason.SPREAD_TOO_WIDE,
                    f"spread={spread:.6f} above max_spread={self.max_spread:.6f}",
                    "pre_trade.liquidity",
                    batch_index,
                    signal_index,
                    signal,
                )
        return None

    def _order_request(self, signal: Signal) -> OrderRequest:
        return OrderRequest(
            market_id=signal.market_id,
            token_id=signal.token_id,
            side=signal.side,
            quantity=signal.size,
            limit_price=signal.market_price,
            strategy=signal.strategy,
            metadata={"reason": signal.reason, "edge": signal.edge},
        )

    def _rejection(
        self,
        reason: BacktestRejectReason,
        message: str,
        stage: str,
        batch_index: int,
        signal_index: int | None,
        signal: Signal,
        request: OrderRequest | None = None,
    ) -> BacktestRejection:
        return BacktestRejection(
            reason=reason,
            message=message,
            stage=stage,
            batch_index=batch_index,
            signal_index=signal_index,
            market_id=signal.market_id,
            token_id=signal.token_id,
            signal=signal,
            request=request,
        )

    def _record_error(
        self,
        errors: list[BacktestError],
        exc: Exception,
        *,
        stage: str,
        batch_index: int,
        strict: bool,
        signal_index: int | None = None,
        market_id: str | None = None,
        token_id: str | None = None,
    ) -> None:
        if strict:
            raise exc
        errors.append(
            BacktestError(
                error_type=type(exc).__name__,
                message=str(exc),
                stage=stage,
                batch_index=batch_index,
                signal_index=signal_index,
                market_id=market_id,
                token_id=token_id,
                exception_repr=repr(exc),
            )
        )

    def _reason_from_broker_value_error(self, exc: ValueError) -> BacktestRejectReason:
        """Map known broker/fill ValueError messages to stable audit reasons."""
        message = str(exc).lower()
        if "insufficient cash" in message:
            return BacktestRejectReason.INSUFFICIENT_CASH
        if "partial fill depth limit" in message:
            return BacktestRejectReason.PARTIAL_FILL_DEPTH_LIMIT
        if "zero depth" in message:
            return BacktestRejectReason.ZERO_DEPTH
        if any(
            fragment in message
            for fragment in ("max_order_notional", "max_position_notional", "max_total_exposure", "short selling")
        ):
            return BacktestRejectReason.RISK_LIMIT
        if "price" in message:
            return BacktestRejectReason.INVALID_PRICE
        if "fill" in message:
            return BacktestRejectReason.FILL_NOT_POSSIBLE
        return BacktestRejectReason.BROKER_REJECT

    def _marks(self, batch: list[OrderBookSnapshot]) -> dict[str, float]:
        return {book.token_id: book.midpoint or book.best_bid or book.best_ask or 0.0 for book in batch}

    def _metrics(
        self,
        equity_curve: list[float],
        trades: list[PaperTrade],
        signals: list[Signal],
        rejections: list[BacktestRejection],
        errors: list[BacktestError],
        strict: bool,
    ) -> dict[str, Any]:
        total_signals = len(signals)
        trade_count = len(trades)
        rejection_count = len(rejections)
        error_count = len(errors)
        requested_notional = sum(max(signal.size, 0.0) * max(signal.market_price, 0.0) for signal in signals)
        filled_notional = sum(trade.notional for trade in trades)
        partial_fills = sum(1 for trade in trades if float(trade.metadata.get("unfilled_size", 0.0)) > 1e-12)
        rejection_by_reason = Counter(rejection.reason.value for rejection in rejections)
        rejection_by_stage = Counter(rejection.stage for rejection in rejections)
        errors_by_type = Counter(error.error_type for error in errors)
        config_hash = self.config_hash or self.effective_config.get("config_hash")
        return {
            "config_hash": config_hash or "",
            "strict_backtest": strict,
            "initial_cash": self.broker.starting_cash,
            "min_edge_net": self.min_edge,
            "max_spread": self.max_spread,
            "total_return": total_return(equity_curve),
            "max_drawdown": max_drawdown(equity_curve),
            "sharpe_like": sharpe_like(equity_curve),
            "total_signals": total_signals,
            "trade_count": trade_count,
            "trades": trade_count,
            "rejections": rejection_count,
            "errors": error_count,
            "rejection_rate": rejection_count / total_signals if total_signals else 0.0,
            "fill_rate": trade_count / total_signals if total_signals else 0.0,
            "rejections_by_reason": dict(sorted(rejection_by_reason.items())),
            "rejections_by_stage": dict(sorted(rejection_by_stage.items())),
            "errors_by_type": dict(sorted(errors_by_type.items())),
            "net_pnl": equity_curve[-1] - equity_curve[0] if equity_curve else 0.0,
            "total_fees": sum(trade.fee for trade in trades),
            "total_requested_notional": requested_notional,
            "total_filled_notional": filled_notional,
            "partial_fills_count": partial_fills,
            "unfilled_notional": max(requested_notional - filled_notional, 0.0),
        }


__all__ = [
    "BacktestEngine",
    "BacktestError",
    "BacktestRejectReason",
    "BacktestRejection",
    "BacktestResult",
]
