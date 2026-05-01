"""Paper trading report helpers."""

from __future__ import annotations

from pm_sports.backtesting.engine import BacktestResult
from pm_sports.backtesting.reports import markdown_report


def paper_markdown_report(result: BacktestResult) -> str:
    return markdown_report(result)


__all__ = ["paper_markdown_report"]
