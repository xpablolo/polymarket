"""CSV/JSONL storage for BTC 5m overreaction observer artifacts."""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, fields, is_dataclass
from pathlib import Path
from typing import Any

from pm_sports.research.crypto_5m.diagnostics import EarlyWindowExtreme, NearMissDiagnostic
from pm_sports.research.crypto_5m.paper import PaperExitTradeRow, ForwardPaperSignalRow
from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, KCaptureDiagnostic, OverreactionSignal, SignalMarkout


class Crypto5MStore:
    def __init__(self, output_dir: str | Path) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_schema_files()

    @property
    def windows_path(self) -> Path:
        return self.output_dir / "windows.csv"

    @property
    def snapshots_path(self) -> Path:
        return self.output_dir / "snapshots.jsonl"

    @property
    def signals_path(self) -> Path:
        return self.output_dir / "signals.csv"

    @property
    def signal_markouts_path(self) -> Path:
        return self.output_dir / "signal_markouts.csv"

    @property
    def forward_paper_signals_path(self) -> Path:
        return self.output_dir / "forward_paper_signals.csv"

    @property
    def paper_summary_path(self) -> Path:
        return self.output_dir / "paper_summary.json"

    @property
    def paper_strategy_summary_path(self) -> Path:
        return self.output_dir / "paper_strategy_summary.json"

    @property
    def paper_trades_path(self) -> Path:
        return self.output_dir / "paper_trades.csv"

    @property
    def paper_exit_summary_path(self) -> Path:
        return self.output_dir / "paper_exit_summary.json"

    @property
    def paper_strategy_exit_summary_path(self) -> Path:
        return self.output_dir / "paper_strategy_exit_summary.csv"

    @property
    def summary_path(self) -> Path:
        return self.output_dir / "observer_summary.json"

    @property
    def early_window_extremes_path(self) -> Path:
        return self.output_dir / "early_window_extremes.csv"

    @property
    def near_misses_path(self) -> Path:
        return self.output_dir / "near_misses.csv"

    @property
    def k_diagnostics_path(self) -> Path:
        return self.output_dir / "k_diagnostics.csv"

    @property
    def rtds_ticks_sample_path(self) -> Path:
        return self.output_dir / "rtds_ticks_sample.jsonl"

    def _ensure_schema_files(self) -> None:
        self.snapshots_path.touch(exist_ok=True)
        _ensure_csv_header(self.windows_path, _dataclass_fieldnames(BTC5MMarketWindow))
        _ensure_csv_header(self.signals_path, _dataclass_fieldnames(OverreactionSignal))
        _ensure_csv_header(self.signal_markouts_path, _dataclass_fieldnames(SignalMarkout))
        _ensure_csv_header(self.forward_paper_signals_path, _dataclass_fieldnames(ForwardPaperSignalRow))
        _ensure_csv_header(self.paper_trades_path, _dataclass_fieldnames(PaperExitTradeRow))
        _ensure_csv_header(self.paper_strategy_exit_summary_path, _paper_strategy_exit_summary_fieldnames())
        _ensure_csv_header(self.early_window_extremes_path, _dataclass_fieldnames(EarlyWindowExtreme))
        _ensure_csv_header(self.near_misses_path, _dataclass_fieldnames(NearMissDiagnostic))
        _ensure_csv_header(self.k_diagnostics_path, _dataclass_fieldnames(KCaptureDiagnostic))
        self.rtds_ticks_sample_path.touch(exist_ok=True)

    def write_window(self, window: Any) -> None:
        _append_csv(self.windows_path, _flatten(_to_dict(window)))

    def write_snapshot(self, snapshot: Any) -> None:
        with self.snapshots_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_to_dict(snapshot), sort_keys=True, default=str) + "\n")

    def write_signal(self, signal: Any) -> None:
        _append_csv(self.signals_path, _flatten(_to_dict(signal)))

    def write_markout(self, markout: Any) -> None:
        _append_csv(self.signal_markouts_path, _flatten(_to_dict(markout)))

    def write_forward_paper_signals(self, rows: list[Any]) -> None:
        _rewrite_csv(self.forward_paper_signals_path, [_flatten(_to_dict(row)) for row in rows], _dataclass_fieldnames(ForwardPaperSignalRow))

    def write_paper_summary(self, summary: dict[str, Any]) -> None:
        self.paper_summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, default=str), encoding="utf-8")

    def write_paper_strategy_summary(self, summary: list[dict[str, Any]]) -> None:
        self.paper_strategy_summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, default=str), encoding="utf-8")

    def write_paper_trades(self, rows: list[Any]) -> None:
        _rewrite_csv(self.paper_trades_path, [_flatten(_to_dict(row)) for row in rows], _dataclass_fieldnames(PaperExitTradeRow))

    def write_paper_exit_summary(self, summary: dict[str, Any]) -> None:
        self.paper_exit_summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, default=str), encoding="utf-8")

    def write_paper_strategy_exit_summary(self, rows: list[dict[str, Any]]) -> None:
        _rewrite_csv(self.paper_strategy_exit_summary_path, [_flatten(row) for row in rows], _paper_strategy_exit_summary_fieldnames())

    def write_early_window_extremes(self, rows: list[Any]) -> None:
        _rewrite_csv(self.early_window_extremes_path, [_flatten(_to_dict(row)) for row in rows], _dataclass_fieldnames(EarlyWindowExtreme))

    def write_near_misses(self, rows: list[Any]) -> None:
        _rewrite_csv(self.near_misses_path, [_flatten(_to_dict(row)) for row in rows], _dataclass_fieldnames(NearMissDiagnostic))

    def write_k_diagnostics(self, rows: list[Any]) -> None:
        _rewrite_csv(self.k_diagnostics_path, [_flatten(_to_dict(row)) for row in rows], _dataclass_fieldnames(KCaptureDiagnostic))

    def write_summary(self, summary: dict[str, Any]) -> None:
        self.summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, default=str), encoding="utf-8")


def _append_csv(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(row.keys()), extrasaction="ignore")
        if not exists:
            writer.writeheader()
        writer.writerow(row)


def _to_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if is_dataclass(value):
        return asdict(value)
    return dict(value)


def _flatten(row: dict[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in row.items():
        flat[key] = json.dumps(value, sort_keys=True, default=str) if isinstance(value, (dict, list, tuple)) else value
    return flat


def _ensure_csv_header(path: Path, fieldnames: list[str]) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        csv.DictWriter(fh, fieldnames=fieldnames).writeheader()


def _dataclass_fieldnames(cls: type[Any]) -> list[str]:
    return [field.name for field in fields(cls)]


def _paper_strategy_exit_summary_fieldnames() -> list[str]:
    return [
        "strategy_id",
        "display_name",
        "signal_type",
        "exit_policy",
        "exit_policy_display",
        "policy_kind",
        "attempts_count",
        "total_trades",
        "sim_positions",
        "filled_positions",
        "rejected_attempts",
        "rejection_rate",
        "open_positions",
        "normalized_positions",
        "no_exit_positions",
        "open_trades",
        "closed_trades",
        "completed_trades",
        "normalized_trades",
        "no_exit_trades",
        "filled_trades",
        "clean_trades",
        "hit_rate",
        "hit_rate_clean",
        "win_rate",
        "wr_closed",
        "wr",
        "win_rate_clean",
        "sim_win_rate",
        "sim_win_rate_clean",
        "avg_pnl",
        "avg_realized_sim_pnl",
        "median_realized_sim_pnl",
        "total_pnl",
        "total_realized_sim_pnl",
        "final_sim_pnl",
        "total_final_sim_pnl",
        "avg_final_sim_pnl",
        "median_final_sim_pnl",
        "best_final_sim_pnl",
        "worst_final_sim_pnl",
        "avg_final_sim_return_pct",
        "median_final_sim_return_pct",
        "avg_seconds_to_normalize",
        "median_seconds_to_normalize",
        "avg_return_pct",
        "avg_realized_return_pct",
        "median_realized_return_pct",
        "median_exit_time_seconds",
        "median_time_to_exit_seconds",
        "open_mark_to_market_pnl",
        "total_open_mark_to_market_pnl",
        "live_mark_to_market_pnl",
        "total_live_mark_to_market_pnl",
        "total_no_exit_mark_to_market_pnl",
        "avg_open_mark_to_market_return_pct",
        "avg_live_mark_to_market_return_pct",
        "valid_k_trades",
        "missing_k_trades",
        "stale_feed_trades",
        "insufficient_top_ask_size_trades",
        "clean_sample_rate",
        "current_target_bid",
        "current_target_label",
        "current_target",
        "current_positions",
    ]


def _rewrite_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
