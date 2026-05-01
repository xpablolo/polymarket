"""Markdown/Rich backtest reporting."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pm_sports.backtesting.models import BacktestResult


def markdown_report(result: BacktestResult) -> str:
    lines = ["# Backtest Report", "", "## Summary"]
    summary_keys = [
        "config_hash",
        "strict_backtest",
        "initial_cash",
        "min_edge_net",
        "max_spread",
        "total_signals",
        "trade_count",
        "rejections",
        "errors",
        "rejection_rate",
        "fill_rate",
        "net_pnl",
        "total_fees",
        "total_requested_notional",
        "total_filled_notional",
        "partial_fills_count",
        "unfilled_notional",
    ]
    for key in summary_keys:
        if key in result.metrics:
            lines.append(f"- **{key}**: {_format_metric(result.metrics[key])}")

    lines.extend(["", "## Metrics"])
    for key, value in result.metrics.items():
        if key in summary_keys or isinstance(value, dict):
            continue
        lines.append(f"- **{key}**: {_format_metric(value)}")

    lines.extend(["", "## Rejections by reason"])
    rejections_by_reason = result.metrics.get("rejections_by_reason", {})
    if rejections_by_reason:
        for reason, count in rejections_by_reason.items():
            lines.append(f"- **{reason}**: {count}")
    else:
        lines.append("- None")

    lines.extend(["", "## Rejections by stage"])
    rejections_by_stage = result.metrics.get("rejections_by_stage", {})
    if rejections_by_stage:
        for stage, count in rejections_by_stage.items():
            lines.append(f"- **{stage}**: {count}")
    else:
        lines.append("- None")

    lines.extend(["", "## Errors by type"])
    errors_by_type = result.metrics.get("errors_by_type", {})
    if errors_by_type:
        for error_type, count in errors_by_type.items():
            lines.append(f"- **{error_type}**: {count}")
    else:
        lines.append("- None")

    if result.effective_config:
        lines.extend(["", "## Effective config"])
        for key, value in sorted(_flatten_mapping(result.effective_config).items()):
            lines.append(f"- **{key}**: {_format_metric(value)}")

    lines.extend(["", "## Trades", f"Total trades: {len(result.trades)}"])
    return "\n".join(lines) + "\n"


def print_rich_report(result: BacktestResult) -> None:
    try:
        from rich.console import Console
        from rich.table import Table
    except Exception:
        print(markdown_report(result))
        return
    table = Table(title="Backtest Metrics")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    for key, value in result.metrics.items():
        table.add_row(key, _format_metric(value))
    Console().print(table)


def _format_metric(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6f}"
    if isinstance(value, dict):
        if not value:
            return "{}"
        return ", ".join(f"{key}={item}" for key, item in value.items())
    return str(value)


def _flatten_mapping(mapping: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    for key, value in mapping.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            flattened.update(_flatten_mapping(value, path))
        else:
            flattened[path] = value
    return flattened


__all__ = ["markdown_report", "print_rich_report"]
