"""Reporting helpers for BTC 5m overreaction observer runs."""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from pm_sports.research.crypto_5m.diagnostics import (
    build_early_window_extremes,
    build_k_quality_summary,
    build_near_misses,
    build_snapshot_quality_summary,
    build_threshold_sweep,
)


def build_observer_summary(
    *,
    windows: Iterable[Any],
    snapshots: Iterable[Any],
    signals: Iterable[Any],
    markouts: Iterable[Any],
    rtds_warnings: Iterable[str] = (),
    early_window_extremes: Iterable[Any] | None = None,
    near_misses: Iterable[Any] | None = None,
    k_diagnostics: Iterable[Any] | None = None,
    rtds_stats: Any | None = None,
) -> dict[str, Any]:
    window_list = list(windows)
    snapshot_list = list(snapshots)
    signal_list = list(signals)
    markout_list = list(markouts)
    extremes = list(early_window_extremes) if early_window_extremes is not None else build_early_window_extremes(window_list, snapshot_list)
    near_miss_list = list(near_misses) if near_misses is not None else build_near_misses(extremes)
    k_diag_list = list(k_diagnostics) if k_diagnostics is not None else None
    warning_counter: Counter[str] = Counter()
    for obj in [*window_list, *snapshot_list, *signal_list, *markout_list]:
        for warning in getattr(obj, "warnings", []) or []:
            warning_counter[str(warning)] += 1
    for warning in rtds_warnings:
        warning_counter[str(warning)] += 1
    summary: dict[str, Any] = {
        "n_windows": len(window_list),
        "n_snapshots": len(snapshot_list),
        "n_signals": len(signal_list),
        "n_markouts": len(markout_list),
        "warning_counts": dict(warning_counter),
        "signals_by_underdog": dict(Counter(getattr(signal, "underdog_outcome", "") for signal in signal_list)),
        "recovered_05_count": sum(1 for markout in markout_list if getattr(markout, "recovered_05", False)),
        "recovered_10_count": sum(1 for markout in markout_list if getattr(markout, "recovered_10", False)),
        "reached_30_count": sum(1 for markout in markout_list if getattr(markout, "reached_30", False)),
        "reached_40_count": sum(1 for markout in markout_list if getattr(markout, "reached_40", False)),
        "reached_50_count": sum(1 for markout in markout_list if getattr(markout, "reached_50", False)),
        "early_window_extreme_count": len(extremes),
        "near_miss_count": len(near_miss_list),
        "threshold_sweep": build_threshold_sweep(extremes),
    }
    summary.update(build_k_quality_summary(window_list, snapshot_list, k_diagnostics=k_diag_list, rtds_stats=rtds_stats))
    summary.update(build_snapshot_quality_summary(snapshot_list))
    summary["max_favored_mid_first_60s"] = _max(getattr(row, "max_favored_mid_0_60s", None) for row in extremes)
    summary["thresholds_crossed_counts"] = {
        key: value.get("windows_crossed", 0) for key, value in summary["threshold_sweep"].items()
    }
    summary["main_zero_signal_reason"] = _main_zero_signal_reason(near_miss_list) if not signal_list else "signals_detected"
    return summary


def print_console_summary(summary: dict[str, Any]) -> None:
    print("\nBTC 5m early-overreaction observer summary")
    print(f"  windows:   {summary.get('n_windows', summary.get('windows_observed', 0))}")
    print(f"  snapshots: {summary.get('n_snapshots', summary.get('snapshots_total', 0))}")
    print(f"  signals:   {summary.get('n_signals', 0)}")
    print(f"  markouts:  {summary.get('n_markouts', 0)}")
    print(f"  max favored mid first 60s: {summary.get('max_favored_mid_first_60s')}")
    print("  K diagnostics:")
    print(f"    valid K windows: {summary.get('windows_with_valid_k', 0)} / {summary.get('windows_observed', summary.get('n_windows', 0))} ({summary.get('pct_windows_with_valid_k')}%)")
    print(f"    missing open tick: {summary.get('windows_missing_open_tick', 0)}")
    print(f"    run started mid-window: {summary.get('run_started_mid_window')}")
    print(f"    next full window captured K: {summary.get('next_full_window_captured_k')}")
    print(f"    chainlink ticks parsed: {summary.get('chainlink_ticks_parsed', 0)} / raw {summary.get('chainlink_ticks_received', 0)}; parse_errors={summary.get('chainlink_parse_errors', 0)}")
    print(f"    avg Chainlink tick interval seconds: {summary.get('avg_chainlink_tick_interval_seconds')}")
    print("  threshold sweep:")
    for threshold, row in (summary.get("threshold_sweep") or {}).items():
        print(
            f"    >= {threshold}: crossed={row.get('windows_crossed', 0)} "
            f"pct={row.get('pct_windows_crossed')} "
            f"reached30={row.get('pct_reached_030_after_cross')} "
            f"recovered+5c={row.get('pct_recovered_plus_05c')}"
        )
    if summary.get("n_signals", 0) == 0:
        print(f"  0 signals detected; main diagnostic reason: {summary.get('main_zero_signal_reason')}")
    warnings = summary.get("warning_counts") or {}
    print(f"  warnings:  {sum(warnings.values())}")
    for warning, count in sorted(warnings.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
        print(f"    {count}x {warning}")


def _main_zero_signal_reason(near_misses: Iterable[Any]) -> str:
    counts: Counter[str] = Counter()
    for row in near_misses:
        for reason in str(getattr(row, "blocking_reasons", "")).split(";"):
            if reason and reason != "missing_k_report_only":
                counts[reason] += 1
    return counts.most_common(1)[0][0] if counts else "no_near_miss_diagnostics"


def _max(values: Iterable[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return max(clean) if clean else None
