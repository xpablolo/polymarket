"""Diagnostics for BTC 5m early-window overreaction research.

Research-only behavioral analytics. No wallet/auth/orders/trading/backtest.
"""
from __future__ import annotations

import csv
import json
import math
import statistics
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Iterable

from pm_sports.research.crypto_5m.overreaction import OverreactionConfig, summarize_markout_from_snapshots
from pm_sports.research.crypto_5m.schemas import (
    BTC5MMarketWindow,
    KCaptureDiagnostic,
    MarketSnapshot,
    NormalizedOrderBook,
    OrderBookLevel,
    OverreactionSignal,
    SignalMarkout,
)

THRESHOLDS: tuple[float, ...] = (0.70, 0.75, 0.80, 0.85, 0.90)
RECOVERY_THRESHOLDS: tuple[float, ...] = (0.30, 0.35, 0.40, 0.45, 0.50)


@dataclass(slots=True)
class EarlyWindowExtreme:
    window_slug: str
    condition_id: str
    start_ts: int | None
    end_ts: int | None
    valid_k: bool
    price_to_beat: float | None
    price_to_beat_status: str
    snapshots_total: int
    snapshots_first_60s: int
    first_snapshot_ts: int | None
    last_snapshot_ts: int | None
    max_up_mid_0_60s: float | None
    max_down_mid_0_60s: float | None
    min_up_mid_0_60s: float | None
    min_down_mid_0_60s: float | None
    max_favored_mid_0_60s: float | None
    favored_side_at_max_0_60s: str
    seconds_from_start_at_max: float | None
    seconds_to_end_at_max: float | None
    up_bid_at_max: float | None
    up_ask_at_max: float | None
    up_mid_at_max: float | None
    down_bid_at_max: float | None
    down_ask_at_max: float | None
    down_mid_at_max: float | None
    underdog_side_at_max: str
    underdog_bid_at_max: float | None
    underdog_ask_at_max: float | None
    underdog_mid_at_max: float | None
    underdog_spread_at_max: float | None
    favored_bid_at_max: float | None
    favored_ask_at_max: float | None
    favored_spread_at_max: float | None
    chainlink_btc_at_max: float | None
    binance_btc_at_max: float | None
    btc_distance_bps_at_max: float | None
    abs_btc_distance_bps_at_max: float | None
    max_underdog_bid_after_max: float | None
    max_underdog_mid_after_max: float | None
    min_underdog_bid_after_max: float | None
    final_underdog_bid_observed: float | None
    reached_030_after_max: bool
    reached_035_after_max: bool
    reached_040_after_max: bool
    reached_045_after_max: bool
    reached_050_after_max: bool
    recovered_plus_05c_after_max: bool
    recovered_plus_10c_after_max: bool
    seconds_to_reach_030: float | None
    seconds_to_reach_035: float | None
    seconds_to_reach_040: float | None
    seconds_to_reach_045: float | None
    seconds_to_reach_050: float | None
    seconds_to_recover_plus_05c: float | None
    seconds_to_recover_plus_10c: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class NearMissDiagnostic:
    window_slug: str
    threshold: float
    crossed_threshold: bool
    max_favored_mid_0_60s: float | None
    favored_side: str
    seconds_from_start_at_max: float | None
    underdog_bid_at_max: float | None
    underdog_ask_at_max: float | None
    underdog_spread_at_max: float | None
    time_remaining_at_max: float | None
    valid_k: bool
    btc_distance_bps_at_max: float | None
    would_pass_time_filter: bool
    would_pass_underdog_ask_filter: bool
    would_pass_spread_filter: bool
    would_pass_depth_filter: bool
    would_pass_k_available_filter: bool
    blocking_reasons: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_early_window_extremes(windows: Iterable[BTC5MMarketWindow], snapshots: Iterable[MarketSnapshot]) -> list[EarlyWindowExtreme]:
    snapshots_by_slug: dict[str, list[MarketSnapshot]] = {}
    for snapshot in snapshots:
        snapshots_by_slug.setdefault(snapshot.market_slug, []).append(snapshot)
    rows: list[EarlyWindowExtreme] = []
    for window in windows:
        window_snaps = sorted(snapshots_by_slug.get(window.market_slug, []), key=lambda s: s.ts_ms)
        rows.append(_build_window_extreme(window, window_snaps))
    return rows


def _build_window_extreme(window: BTC5MMarketWindow, snapshots: list[MarketSnapshot]) -> EarlyWindowExtreme:
    first_60 = [s for s in snapshots if _seconds_from_start(s, window.start_ts) is not None and 0 <= (_seconds_from_start(s, window.start_ts) or 0) <= 60]
    valid_k, k_price, k_status = _k_from_snapshots(snapshots)
    if not first_60:
        return EarlyWindowExtreme(
            window_slug=window.market_slug,
            condition_id=window.condition_id,
            start_ts=window.start_ts,
            end_ts=window.end_ts,
            valid_k=valid_k,
            price_to_beat=k_price,
            price_to_beat_status=k_status,
            snapshots_total=len(snapshots),
            snapshots_first_60s=0,
            first_snapshot_ts=snapshots[0].ts_ms if snapshots else None,
            last_snapshot_ts=snapshots[-1].ts_ms if snapshots else None,
            max_up_mid_0_60s=None,
            max_down_mid_0_60s=None,
            min_up_mid_0_60s=None,
            min_down_mid_0_60s=None,
            max_favored_mid_0_60s=None,
            favored_side_at_max_0_60s="",
            seconds_from_start_at_max=None,
            seconds_to_end_at_max=None,
            up_bid_at_max=None,
            up_ask_at_max=None,
            up_mid_at_max=None,
            down_bid_at_max=None,
            down_ask_at_max=None,
            down_mid_at_max=None,
            underdog_side_at_max="",
            underdog_bid_at_max=None,
            underdog_ask_at_max=None,
            underdog_mid_at_max=None,
            underdog_spread_at_max=None,
            favored_bid_at_max=None,
            favored_ask_at_max=None,
            favored_spread_at_max=None,
            chainlink_btc_at_max=None,
            binance_btc_at_max=None,
            btc_distance_bps_at_max=None,
            abs_btc_distance_bps_at_max=None,
            max_underdog_bid_after_max=None,
            max_underdog_mid_after_max=None,
            min_underdog_bid_after_max=None,
            final_underdog_bid_observed=None,
            reached_030_after_max=False,
            reached_035_after_max=False,
            reached_040_after_max=False,
            reached_045_after_max=False,
            reached_050_after_max=False,
            recovered_plus_05c_after_max=False,
            recovered_plus_10c_after_max=False,
            seconds_to_reach_030=None,
            seconds_to_reach_035=None,
            seconds_to_reach_040=None,
            seconds_to_reach_045=None,
            seconds_to_reach_050=None,
            seconds_to_recover_plus_05c=None,
            seconds_to_recover_plus_10c=None,
        )
    at_max = max(first_60, key=lambda s: _favored_mid(s) if _favored_mid(s) is not None else -1.0)
    favored_side, favored, underdog_side, underdog = _favored_books(at_max)
    seconds_at_max = _seconds_from_start(at_max, window.start_ts)
    seconds_to_end = (float(window.end_ts) - at_max.ts_ms / 1000.0) if window.end_ts is not None else None
    after = [s for s in snapshots if s.ts_ms >= at_max.ts_ms]
    underdog_bids = [_book_for_side(s, underdog_side).best_bid for s in after if _book_for_side(s, underdog_side).best_bid is not None]
    underdog_mids = [_book_for_side(s, underdog_side).mid for s in after if _book_for_side(s, underdog_side).mid is not None]
    first_reach = {thr: _seconds_to_reach_bid(after, underdog_side, at_max.ts_ms, thr) for thr in RECOVERY_THRESHOLDS}
    base_bid = underdog.best_bid
    seconds_plus_05 = _seconds_to_recover(after, underdog_side, at_max.ts_ms, base_bid, 0.05)
    seconds_plus_10 = _seconds_to_recover(after, underdog_side, at_max.ts_ms, base_bid, 0.10)
    btc_dist = getattr(at_max, "btc_distance_bps", None)
    if btc_dist is None:
        btc_dist = _distance_bps(getattr(at_max, "chainlink_btc", None), k_price)
    return EarlyWindowExtreme(
        window_slug=window.market_slug,
        condition_id=window.condition_id,
        start_ts=window.start_ts,
        end_ts=window.end_ts,
        valid_k=valid_k,
        price_to_beat=k_price,
        price_to_beat_status=k_status,
        snapshots_total=len(snapshots),
        snapshots_first_60s=len(first_60),
        first_snapshot_ts=snapshots[0].ts_ms if snapshots else None,
        last_snapshot_ts=snapshots[-1].ts_ms if snapshots else None,
        max_up_mid_0_60s=_max([s.up.mid for s in first_60]),
        max_down_mid_0_60s=_max([s.down.mid for s in first_60]),
        min_up_mid_0_60s=_min([s.up.mid for s in first_60]),
        min_down_mid_0_60s=_min([s.down.mid for s in first_60]),
        max_favored_mid_0_60s=_favored_mid(at_max),
        favored_side_at_max_0_60s=favored_side,
        seconds_from_start_at_max=seconds_at_max,
        seconds_to_end_at_max=seconds_to_end,
        up_bid_at_max=at_max.up.best_bid,
        up_ask_at_max=at_max.up.best_ask,
        up_mid_at_max=at_max.up.mid,
        down_bid_at_max=at_max.down.best_bid,
        down_ask_at_max=at_max.down.best_ask,
        down_mid_at_max=at_max.down.mid,
        underdog_side_at_max=underdog_side,
        underdog_bid_at_max=underdog.best_bid,
        underdog_ask_at_max=underdog.best_ask,
        underdog_mid_at_max=underdog.mid,
        underdog_spread_at_max=underdog.spread,
        favored_bid_at_max=favored.best_bid,
        favored_ask_at_max=favored.best_ask,
        favored_spread_at_max=favored.spread,
        chainlink_btc_at_max=getattr(at_max, "chainlink_btc", None),
        binance_btc_at_max=getattr(at_max, "binance_btc", None),
        btc_distance_bps_at_max=btc_dist,
        abs_btc_distance_bps_at_max=abs(btc_dist) if btc_dist is not None else None,
        max_underdog_bid_after_max=_max(underdog_bids),
        max_underdog_mid_after_max=_max(underdog_mids),
        min_underdog_bid_after_max=_min(underdog_bids),
        final_underdog_bid_observed=underdog_bids[-1] if underdog_bids else None,
        reached_030_after_max=bool(first_reach[0.30] is not None),
        reached_035_after_max=bool(first_reach[0.35] is not None),
        reached_040_after_max=bool(first_reach[0.40] is not None),
        reached_045_after_max=bool(first_reach[0.45] is not None),
        reached_050_after_max=bool(first_reach[0.50] is not None),
        recovered_plus_05c_after_max=seconds_plus_05 is not None,
        recovered_plus_10c_after_max=seconds_plus_10 is not None,
        seconds_to_reach_030=first_reach[0.30],
        seconds_to_reach_035=first_reach[0.35],
        seconds_to_reach_040=first_reach[0.40],
        seconds_to_reach_045=first_reach[0.45],
        seconds_to_reach_050=first_reach[0.50],
        seconds_to_recover_plus_05c=seconds_plus_05,
        seconds_to_recover_plus_10c=seconds_plus_10,
    )


def build_near_misses(extremes: Iterable[EarlyWindowExtreme], *, config: OverreactionConfig | None = None, thresholds: Iterable[float] = THRESHOLDS, require_k: bool = False) -> list[NearMissDiagnostic]:
    cfg = config or OverreactionConfig()
    rows: list[NearMissDiagnostic] = []
    for extreme in extremes:
        for threshold in thresholds:
            max_mid = extreme.max_favored_mid_0_60s
            crossed = max_mid is not None and max_mid >= threshold
            pass_time = extreme.seconds_from_start_at_max is not None and cfg.min_seconds_from_start <= extreme.seconds_from_start_at_max <= cfg.max_seconds_from_start and (extreme.seconds_to_end_at_max is None or extreme.seconds_to_end_at_max >= cfg.min_time_remaining)
            pass_ask = extreme.underdog_ask_at_max is not None and extreme.underdog_ask_at_max <= cfg.underdog_ask_max
            pass_spread = extreme.underdog_spread_at_max is not None and extreme.underdog_spread_at_max <= cfg.max_underdog_spread
            # Depth is not retained in EarlyWindowExtreme V0.1 output; mark true unless book itself is missing.
            pass_depth = extreme.underdog_ask_at_max is not None
            pass_k = extreme.valid_k or not require_k
            reasons: list[str] = []
            if extreme.snapshots_first_60s <= 0:
                reasons.append("insufficient_snapshots")
            if extreme.underdog_ask_at_max is None or extreme.max_favored_mid_0_60s is None:
                reasons.append("missing_orderbook")
            if not crossed:
                reasons.append("favored_mid_below_threshold")
            if not pass_time:
                if extreme.seconds_to_end_at_max is not None and extreme.seconds_to_end_at_max < cfg.min_time_remaining:
                    reasons.append("time_remaining_too_low")
                else:
                    reasons.append("outside_time_window")
            if not pass_ask:
                reasons.append("underdog_ask_above_max")
            if not pass_spread:
                reasons.append("spread_too_wide")
            if not pass_depth:
                reasons.append("depth_unavailable")
            if require_k and not extreme.valid_k:
                reasons.append("missing_k")
            elif not extreme.valid_k:
                # Report clearly, but not blocking for simple detector.
                reasons.append("missing_k_report_only")
            rows.append(NearMissDiagnostic(
                window_slug=extreme.window_slug,
                threshold=float(threshold),
                crossed_threshold=bool(crossed),
                max_favored_mid_0_60s=max_mid,
                favored_side=extreme.favored_side_at_max_0_60s,
                seconds_from_start_at_max=extreme.seconds_from_start_at_max,
                underdog_bid_at_max=extreme.underdog_bid_at_max,
                underdog_ask_at_max=extreme.underdog_ask_at_max,
                underdog_spread_at_max=extreme.underdog_spread_at_max,
                time_remaining_at_max=extreme.seconds_to_end_at_max,
                valid_k=extreme.valid_k,
                btc_distance_bps_at_max=extreme.btc_distance_bps_at_max,
                would_pass_time_filter=bool(pass_time),
                would_pass_underdog_ask_filter=bool(pass_ask),
                would_pass_spread_filter=bool(pass_spread),
                would_pass_depth_filter=bool(pass_depth),
                would_pass_k_available_filter=bool(pass_k),
                blocking_reasons=";".join(reasons),
            ))
    return rows


def build_threshold_sweep(extremes: Iterable[EarlyWindowExtreme], *, thresholds: Iterable[float] = THRESHOLDS) -> dict[str, dict[str, Any]]:
    rows = list(extremes)
    total = len(rows)
    result: dict[str, dict[str, Any]] = {}
    for threshold in thresholds:
        crossed = [r for r in rows if r.max_favored_mid_0_60s is not None and r.max_favored_mid_0_60s >= threshold]
        asks = [r.underdog_ask_at_max for r in crossed if r.underdog_ask_at_max is not None]
        max_bids = [r.max_underdog_bid_after_max for r in crossed if r.max_underdog_bid_after_max is not None]
        key = f"{threshold:.2f}"
        result[key] = {
            "windows_crossed": len(crossed),
            "pct_windows_crossed": _pct(len(crossed), total),
            "avg_underdog_ask_at_cross": _avg(asks),
            "median_underdog_ask_at_cross": _median(asks),
            "pct_reached_030_after_cross": _pct(sum(r.reached_030_after_max for r in crossed), len(crossed)),
            "pct_reached_035_after_cross": _pct(sum(r.reached_035_after_max for r in crossed), len(crossed)),
            "pct_reached_040_after_cross": _pct(sum(r.reached_040_after_max for r in crossed), len(crossed)),
            "pct_recovered_plus_05c": _pct(sum(r.recovered_plus_05c_after_max for r in crossed), len(crossed)),
            "pct_recovered_plus_10c": _pct(sum(r.recovered_plus_10c_after_max for r in crossed), len(crossed)),
            "avg_max_underdog_bid_after_cross": _avg(max_bids),
            "median_max_underdog_bid_after_cross": _median(max_bids),
        }
    return result


def build_k_diagnostics_from_snapshots(windows: Iterable[BTC5MMarketWindow], snapshots: Iterable[MarketSnapshot]) -> list[KCaptureDiagnostic]:
    by_slug: dict[str, list[MarketSnapshot]] = {}
    for snapshot in snapshots:
        by_slug.setdefault(snapshot.market_slug, []).append(snapshot)
    rows: list[KCaptureDiagnostic] = []
    for window in windows:
        window_snaps = sorted(by_slug.get(window.market_slug, []), key=lambda snap: snap.ts_ms)
        valid, k_price, status = _k_from_snapshots(window_snaps)
        chainlink_snaps = [snap for snap in window_snaps if getattr(snap, "chainlink_btc", None) not in (None, "")]
        if status in {"unknown", "waiting_for_chainlink_open_tick"} and not chainlink_snaps:
            status = "no_chainlink_ticks"
        row = KCaptureDiagnostic(
            window_slug=window.market_slug,
            condition_id=window.condition_id,
            start_ts=window.start_ts,
            end_ts=window.end_ts,
            tracked_from_ms=window_snaps[0].ts_ms if window_snaps else None,
            first_chainlink_tick_source_ts=_int_or_none(getattr(chainlink_snaps[0], "chainlink_ts_source", None)) if chainlink_snaps else None,
            first_chainlink_tick_recv_ts=_int_or_none(getattr(chainlink_snaps[0], "chainlink_ts_recv", None)) if chainlink_snaps else None,
            last_chainlink_tick_source_ts=_int_or_none(getattr(chainlink_snaps[-1], "chainlink_ts_source", None)) if chainlink_snaps else None,
            last_chainlink_tick_recv_ts=_int_or_none(getattr(chainlink_snaps[-1], "chainlink_ts_recv", None)) if chainlink_snaps else None,
            chainlink_ticks_seen=len(chainlink_snaps),
            price_to_beat=k_price,
            k_source_ts_ms=None,
            k_status="valid_k" if valid else status,
            valid_k=valid,
            missing_open_tick=status in {"missing_open_tick", "late_discovery"},
            no_chainlink_ticks=status == "no_chainlink_ticks",
            parse_error=status == "parse_error",
            late_discovery=status == "late_discovery",
            not_tracked=False,
            pending_next_window=status == "pending_next_window",
        )
        rows.append(row)
    return rows


def build_k_quality_summary(windows: Iterable[BTC5MMarketWindow], snapshots: Iterable[MarketSnapshot], *, k_diagnostics: Iterable[KCaptureDiagnostic] | None = None, rtds_stats: Any | None = None) -> dict[str, Any]:
    window_list = list(windows)
    snapshot_list = list(snapshots)
    k_rows = list(k_diagnostics) if k_diagnostics is not None else build_k_diagnostics_from_snapshots(window_list, snapshot_list)
    both_diffs = []
    stale_chainlink = 0
    stale_binance = 0
    by_slug: dict[str, list[MarketSnapshot]] = {}
    for snapshot in snapshot_list:
        by_slug.setdefault(snapshot.market_slug, []).append(snapshot)
        cl = getattr(snapshot, "chainlink_btc", None)
        bn = getattr(snapshot, "binance_btc", None)
        if cl and bn and cl > 0 and bn > 0:
            both_diffs.append(abs(10000.0 * math.log(float(cl) / float(bn))))
        if _is_stale(snapshot.ts_ms, getattr(snapshot, "chainlink_ts_source", None)):
            stale_chainlink += 1
        if _is_stale(snapshot.ts_ms, getattr(snapshot, "binance_ts_source", None)):
            stale_binance += 1
    valid_count = sum(1 for row in k_rows if row.valid_k)
    missing_open_count = sum(1 for row in k_rows if row.missing_open_tick)
    missing_count = sum(1 for row in k_rows if not row.valid_k)
    summary = {
        "windows_observed": len(window_list),
        "windows_with_valid_k": valid_count,
        "windows_missing_open_tick": missing_open_count,
        "valid_k_windows": valid_count,
        "missing_k_windows": missing_count,
        "pct_windows_with_valid_k": _pct(valid_count, len(window_list)),
        "pct_valid_k": _pct(valid_count, len(window_list)),
        "k_status_counts": _counts(row.k_status for row in k_rows),
        "avg_abs_chainlink_binance_bps_when_both_available": _avg(both_diffs),
        "stale_chainlink_snapshot_count": stale_chainlink,
        "stale_binance_snapshot_count": stale_binance,
        "run_started_mid_window": bool(k_rows and k_rows[0].late_discovery),
        "next_full_window_captured_k": any(row.valid_k for row in k_rows[1:]),
        "chainlink_ticks_received": 0,
        "chainlink_ticks_parsed": 0,
        "chainlink_parse_errors": sum(row.chainlink_parse_errors for row in k_rows),
        "first_chainlink_tick_ts": _min(row.first_chainlink_tick_source_ts for row in k_rows),
        "last_chainlink_tick_ts": _max(row.last_chainlink_tick_source_ts for row in k_rows),
        "avg_chainlink_tick_interval_seconds": None,
    }
    if rtds_stats is not None:
        if hasattr(rtds_stats, "to_summary"):
            summary.update(rtds_stats.to_summary())
        elif isinstance(rtds_stats, dict):
            summary.update(rtds_stats)
    return summary


def build_snapshot_quality_summary(snapshots: Iterable[MarketSnapshot]) -> dict[str, Any]:
    rows = list(snapshots)
    mid_sums = [s.synthetic_mid_sum for s in rows if s.synthetic_mid_sum is not None]
    up_spreads = [s.up.spread for s in rows if s.up.spread is not None]
    down_spreads = [s.down.spread for s in rows if s.down.spread is not None]
    return {
        "snapshots_total": len(rows),
        "snapshots_with_both_books": sum(1 for s in rows if s.up.best_bid is not None and s.up.best_ask is not None and s.down.best_bid is not None and s.down.best_ask is not None),
        "snapshots_missing_up_book": sum(1 for s in rows if s.up.best_bid is None or s.up.best_ask is None),
        "snapshots_missing_down_book": sum(1 for s in rows if s.down.best_bid is None or s.down.best_ask is None),
        "snapshots_bad_mid_sum": sum(1 for v in mid_sums if not 0.85 <= v <= 1.15),
        "avg_up_down_mid_sum": _avg(mid_sums),
        "median_up_down_mid_sum": _median(mid_sums),
        "min_up_down_mid_sum": _min(mid_sums),
        "max_up_down_mid_sum": _max(mid_sums),
        "avg_spread_up": _avg(up_spreads),
        "avg_spread_down": _avg(down_spreads),
        "median_spread_up": _median(up_spreads),
        "median_spread_down": _median(down_spreads),
    }


def rebuild_diagnostics(output_dir: str | Path, *, config: OverreactionConfig | None = None) -> dict[str, Any]:
    path = Path(output_dir)
    windows = read_windows_csv(path / "windows.csv")
    snapshots = read_snapshots_jsonl(path / "snapshots.jsonl")
    signals = read_signals_csv(path / "signals.csv") if (path / "signals.csv").exists() else []
    markouts = rebuild_signal_markouts(signals, snapshots, windows)
    extremes = build_early_window_extremes(windows, snapshots)
    near_misses = build_near_misses(extremes, config=config)
    k_diagnostics = build_k_diagnostics_from_snapshots(windows, snapshots)
    write_dataclass_csv(path / "early_window_extremes.csv", extremes, EarlyWindowExtreme)
    write_dataclass_csv(path / "near_misses.csv", near_misses, NearMissDiagnostic)
    write_dataclass_csv(path / "signal_markouts.csv", markouts, SignalMarkout)
    write_dataclass_csv(path / "k_diagnostics.csv", k_diagnostics, KCaptureDiagnostic)
    return {
        "windows": windows,
        "snapshots": snapshots,
        "signals": signals,
        "markouts": markouts,
        "early_window_extremes": extremes,
        "near_misses": near_misses,
        "k_diagnostics": k_diagnostics,
    }


def rebuild_signal_markouts(signals: Iterable[OverreactionSignal], snapshots: Iterable[MarketSnapshot], windows: Iterable[BTC5MMarketWindow]) -> list[SignalMarkout]:
    by_window = {w.market_slug: w for w in windows}
    snaps_by_window: dict[str, list[MarketSnapshot]] = {}
    for snapshot in snapshots:
        snaps_by_window.setdefault(snapshot.market_slug, []).append(snapshot)
    markouts = []
    for signal in signals:
        window = by_window.get(signal.market_slug)
        markouts.append(summarize_markout_from_snapshots(signal, snaps_by_window.get(signal.market_slug, []), window_end_ts=window.end_ts if window else None))
    return markouts


def write_dataclass_csv(path: str | Path, rows: Iterable[Any], cls: type[Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    names = [f.name for f in fields(cls)]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=names)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: _csv_value(getattr(row, name)) for name in names})


def read_windows_csv(path: str | Path) -> list[BTC5MMarketWindow]:
    rows: list[BTC5MMarketWindow] = []
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for raw in csv.DictReader(fh):
            rows.append(BTC5MMarketWindow(
                event_slug=raw.get("event_slug", ""), market_slug=raw.get("market_slug", ""), condition_id=raw.get("condition_id", ""),
                start_ts=_int_or_none(raw.get("start_ts")), end_ts=_int_or_none(raw.get("end_ts")), question=raw.get("question", ""), title=raw.get("title", ""),
                up_token_id=raw.get("up_token_id", ""), down_token_id=raw.get("down_token_id", ""), raw_outcomes=_json_or_empty(raw.get("raw_outcomes")), raw_clob_token_ids=_json_or_empty(raw.get("raw_clob_token_ids")),
                active=_bool(raw.get("active")), closed=_bool(raw.get("closed")), source_url=raw.get("source_url", ""), source_type=raw.get("source_type", ""), warnings=_json_or_empty(raw.get("warnings")),
            ))
    return rows


def read_snapshots_jsonl(path: str | Path) -> list[MarketSnapshot]:
    rows: list[MarketSnapshot] = []
    p = Path(path)
    if not p.exists():
        return rows
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(snapshot_from_dict(json.loads(line)))
    return rows


def read_signals_csv(path: str | Path) -> list[OverreactionSignal]:
    rows: list[OverreactionSignal] = []
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for raw in csv.DictReader(fh):
            if not raw.get("signal_id"):
                continue
            rows.append(OverreactionSignal(
                signal_id=raw.get("signal_id", ""), event_slug=raw.get("event_slug", ""), market_slug=raw.get("market_slug", ""), condition_id=raw.get("condition_id", ""), signal_ts_ms=_int_or_none(raw.get("signal_ts_ms")) or 0,
                seconds_from_start=_float_or_nan(raw.get("seconds_from_start")), time_remaining_seconds=_float_or_nan(raw.get("time_remaining_seconds")), favored_outcome=raw.get("favored_outcome", ""), favored_token_id=raw.get("favored_token_id", ""), favored_mid=_float_or_nan(raw.get("favored_mid")),
                underdog_outcome=raw.get("underdog_outcome", ""), underdog_token_id=raw.get("underdog_token_id", ""), underdog_bid=_float_or_none(raw.get("underdog_bid")), underdog_ask=_float_or_none(raw.get("underdog_ask")), underdog_mid=_float_or_none(raw.get("underdog_mid")), underdog_spread=_float_or_none(raw.get("underdog_spread")), underdog_top_ask_size=_float_or_none(raw.get("underdog_top_ask_size")),
                up_mid=_float_or_none(raw.get("up_mid")), down_mid=_float_or_none(raw.get("down_mid")), k_price=_float_or_none(raw.get("k_price")), btc_price=_float_or_none(raw.get("btc_price")), btc_distance_bps=_float_or_none(raw.get("btc_distance_bps")), reason=raw.get("reason", "early_overreaction"), warnings=_json_or_empty(raw.get("warnings")),
            ))
    return rows


def snapshot_from_dict(raw: dict[str, Any]) -> MarketSnapshot:
    snap = MarketSnapshot(
        event_slug=str(raw.get("event_slug") or ""), market_slug=str(raw.get("market_slug") or ""), condition_id=str(raw.get("condition_id") or ""), ts_ms=int(raw.get("ts_ms") or 0),
        up=_book_from_dict(raw.get("up") or {}), down=_book_from_dict(raw.get("down") or {}), synthetic_mid_sum=_float_or_none(raw.get("synthetic_mid_sum")), synthetic_spread_sum=_float_or_none(raw.get("synthetic_spread_sum")), warnings=list(raw.get("warnings") or []),
    )
    for key in ("chainlink_btc", "chainlink_ts_source", "chainlink_ts_recv", "binance_btc", "binance_ts_source", "binance_ts_recv", "price_to_beat", "price_to_beat_status", "btc_distance_bps"):
        if key in raw:
            setattr(snap, key, raw[key])
    return snap


def _book_from_dict(raw: dict[str, Any]) -> NormalizedOrderBook:
    return NormalizedOrderBook(
        token_id=str(raw.get("token_id") or ""), condition_id=str(raw.get("condition_id") or ""), timestamp=str(raw.get("timestamp") or ""), best_bid=_float_or_none(raw.get("best_bid")), best_ask=_float_or_none(raw.get("best_ask")), mid=_float_or_none(raw.get("mid")), spread=_float_or_none(raw.get("spread")), top_bid_size=_float_or_none(raw.get("top_bid_size")), top_ask_size=_float_or_none(raw.get("top_ask_size")),
        bids=[OrderBookLevel(_float_or_none(x.get("price")) or 0.0, _float_or_none(x.get("size")) or 0.0) for x in raw.get("bids", []) if isinstance(x, dict)], asks=[OrderBookLevel(_float_or_none(x.get("price")) or 0.0, _float_or_none(x.get("size")) or 0.0) for x in raw.get("asks", []) if isinstance(x, dict)], raw=raw.get("raw") or {}, warnings=list(raw.get("warnings") or []),
    )


def _favored_books(snapshot: MarketSnapshot) -> tuple[str, NormalizedOrderBook, str, NormalizedOrderBook]:
    if snapshot.down.mid is None or (snapshot.up.mid is not None and snapshot.up.mid >= snapshot.down.mid):
        return "Up", snapshot.up, "Down", snapshot.down
    return "Down", snapshot.down, "Up", snapshot.up


def _favored_mid(snapshot: MarketSnapshot) -> float | None:
    vals = [v for v in (snapshot.up.mid, snapshot.down.mid) if v is not None]
    return max(vals) if vals else None


def _book_for_side(snapshot: MarketSnapshot, side: str) -> NormalizedOrderBook:
    return snapshot.up if side == "Up" else snapshot.down


def _seconds_from_start(snapshot: MarketSnapshot, start_ts: int | None) -> float | None:
    return (snapshot.ts_ms / 1000.0 - float(start_ts)) if start_ts is not None else None


def _seconds_to_reach_bid(snapshots: Iterable[MarketSnapshot], side: str, base_ts_ms: int, threshold: float) -> float | None:
    for snap in snapshots:
        bid = _book_for_side(snap, side).best_bid
        if bid is not None and bid >= threshold:
            return (snap.ts_ms - base_ts_ms) / 1000.0
    return None


def _seconds_to_recover(snapshots: Iterable[MarketSnapshot], side: str, base_ts_ms: int, base_bid: float | None, increment: float) -> float | None:
    if base_bid is None:
        return None
    return _seconds_to_reach_bid(snapshots, side, base_ts_ms, base_bid + increment)


def _k_from_snapshots(snapshots: list[MarketSnapshot]) -> tuple[bool, float | None, str]:
    prices = [getattr(s, "price_to_beat", None) for s in snapshots if getattr(s, "price_to_beat", None) not in (None, "")]
    if prices:
        return True, _float_or_none(prices[-1]), "valid"
    statuses = [str(getattr(s, "price_to_beat_status", "")) for s in snapshots if getattr(s, "price_to_beat_status", "")]
    for status in ("late_discovery", "missing_open_tick", "parse_error", "no_chainlink_ticks", "not_tracked", "pending_next_window", "waiting_for_chainlink_open_tick"):
        if any(s == status for s in statuses):
            return False, None, status
    return False, None, "unknown"


def _distance_bps(current: Any, k: Any) -> float | None:
    c = _float_or_none(current)
    kk = _float_or_none(k)
    if c is None or kk is None or c <= 0 or kk <= 0:
        return None
    return 10000.0 * math.log(c / kk)


def _is_stale(snapshot_ms: int, source_ms: Any, *, stale_after_ms: int = 10_000) -> bool:
    src = _int_or_none(source_ms)
    return bool(src is not None and snapshot_ms - src > stale_after_ms)


def _counts(values: Iterable[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        key = str(value)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _max(values: Iterable[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return max(clean) if clean else None


def _min(values: Iterable[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return min(clean) if clean else None


def _avg(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return sum(clean) / len(clean) if clean else None


def _median(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return statistics.median(clean) if clean else None


def _pct(numer: int | float, denom: int | float) -> float | None:
    return (100.0 * float(numer) / float(denom)) if denom else None


def _csv_value(value: Any) -> Any:
    if isinstance(value, (list, dict, tuple)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _json_or_empty(value: Any) -> list[Any]:
    if not value:
        return []
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(str(value))
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def _int_or_none(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, "", "None"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _float_or_nan(value: Any) -> float:
    parsed = _float_or_none(value)
    return parsed if parsed is not None else float("nan")


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}
