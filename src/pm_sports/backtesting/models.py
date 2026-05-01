"""Auditable backtest result models."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pm_sports.execution.fill_models import FillResult
from pm_sports.schemas import OrderRequest, PaperTrade, Signal


class BacktestRejectReason(StrEnum):
    """Stable rejection reason codes for expected, non-exceptional backtest rejects."""

    NO_BID_ASK = "NO_BID_ASK"
    SPREAD_TOO_WIDE = "SPREAD_TOO_WIDE"
    EDGE_TOO_SMALL = "EDGE_TOO_SMALL"
    INSUFFICIENT_CASH = "INSUFFICIENT_CASH"
    RISK_LIMIT = "RISK_LIMIT"
    ZERO_DEPTH = "ZERO_DEPTH"
    PARTIAL_FILL_DEPTH_LIMIT = "PARTIAL_FILL_DEPTH_LIMIT"
    FILL_NOT_POSSIBLE = "FILL_NOT_POSSIBLE"
    INVALID_PRICE = "INVALID_PRICE"
    DATA_MISSING = "DATA_MISSING"
    BROKER_REJECT = "BROKER_REJECT"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


@dataclass(frozen=True, slots=True)
class BacktestRejection:
    """Expected rejection that must be visible in backtest outputs."""

    reason: BacktestRejectReason
    message: str
    stage: str
    batch_index: int
    signal_index: int | None = None
    market_id: str | None = None
    token_id: str | None = None
    signal: Signal | None = None
    request: OrderRequest | None = None


@dataclass(frozen=True, slots=True)
class BacktestError:
    """Unexpected error captured only when run(strict=False)."""

    error_type: str
    message: str
    stage: str
    batch_index: int
    signal_index: int | None = None
    market_id: str | None = None
    token_id: str | None = None
    exception_repr: str | None = None


@dataclass(slots=True)
class BacktestResult:
    """Complete, auditable backtest output."""

    trades: list[PaperTrade]
    signals: list[Signal]
    rejections: list[BacktestRejection]
    errors: list[BacktestError]
    equity_curve: list[float]
    metrics: dict[str, Any] = field(default_factory=dict)
    effective_config: dict[str, Any] = field(default_factory=dict)
    config_hash: str | None = None
    strict: bool = True


__all__ = [
    "BacktestError",
    "BacktestRejectReason",
    "BacktestRejection",
    "BacktestResult",
    "FillResult",
]
