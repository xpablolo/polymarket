#!/usr/bin/env python3
"""Run the BTC 5-minute Up/Down early-overreaction observer.

Research-only: public/no-auth Gamma, CLOB read, and optional RTDS endpoints.
No wallet/auth/private keys/orders/broker/real trading/paper trading/backtest.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from pm_sports.research.crypto_5m.discovery import GammaClient, discover_btc_5m_window
from pm_sports.research.crypto_5m.orderbook import ClobOrderBookClient, fetch_market_snapshot
from pm_sports.research.crypto_5m.diagnostics import build_early_window_extremes, build_near_misses, rebuild_diagnostics
from pm_sports.research.crypto_5m.k_capture import KCaptureManager
from pm_sports.research.crypto_5m.overreaction import OverreactionConfig, SignalMarkoutTracker, detect_early_overreaction
from pm_sports.research.crypto_5m.price_to_beat import PriceToBeatTracker
from pm_sports.research.crypto_5m.reports import build_observer_summary, print_console_summary
from pm_sports.research.crypto_5m.rtds import RTDSCollector
from pm_sports.research.crypto_5m.store import Crypto5MStore


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BTC 5m Up/Down Polymarket early-overreaction observer (research-only).")
    parser.add_argument("--dry-run-discovery-only", action="store_true", help="Discover current BTC 5m window, fetch orderbooks once, print sanity checks, then exit.")
    parser.add_argument("--duration-minutes", type=float, default=15.0, help="Live observer duration in minutes.")
    parser.add_argument("--output-dir", default="data/reports/crypto_5m/overreaction", help="Artifact output directory.")
    parser.add_argument("--poll-orderbook-seconds", type=float, default=1.0, help="Seconds between public CLOB orderbook polls.")
    parser.add_argument("--use-rtds", action="store_true", help="Use public Polymarket RTDS BTC price websocket.")
    parser.add_argument("--gamma-base-url", default="https://gamma-api.polymarket.com", help="Public Gamma API base URL.")
    parser.add_argument("--clob-base-url", default="https://clob.polymarket.com", help="Public CLOB API base URL.")
    parser.add_argument("--favored-mid-threshold", type=float, default=0.80, help="Official detector favored midpoint threshold.")
    parser.add_argument("--underdog-ask-max", type=float, default=0.25, help="Official detector underdog ask maximum.")
    parser.add_argument("--max-seconds-from-start", type=float, default=60.0, help="Official detector max seconds from window start.")
    parser.add_argument("--min-time-remaining", type=float, default=240.0, help="Official detector minimum seconds remaining.")
    parser.add_argument("--analyze-existing-run", default="", help="Replay/analyze an existing output directory from windows.csv and snapshots.jsonl.")
    parser.add_argument("--rtds-sample-limit", type=int, default=2000, help="Max raw Chainlink RTDS samples to write to rtds_ticks_sample.jsonl.")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
    if args.analyze_existing_run:
        return _analyze_existing_run(args)
    gamma = GammaClient(args.gamma_base_url)
    clob = ClobOrderBookClient(args.clob_base_url)
    window = discover_btc_5m_window(gamma_client=gamma)
    snapshot = fetch_market_snapshot(window, client=clob)
    tracker = PriceToBeatTracker(window_start_ms=(window.start_ts or int(time.time())) * 1000, observer_started_ms=int(time.time() * 1000))
    _print_discovery(window, snapshot, tracker)
    if args.dry_run_discovery_only:
        return 0
    return asyncio.run(_run_live(args, window, clob, tracker))


def _config_from_args(args: argparse.Namespace) -> OverreactionConfig:
    return OverreactionConfig(
        favored_mid_threshold=float(args.favored_mid_threshold),
        underdog_ask_max=float(args.underdog_ask_max),
        max_seconds_from_start=float(args.max_seconds_from_start),
        min_time_remaining=float(args.min_time_remaining),
    )


def _analyze_existing_run(args: argparse.Namespace) -> int:
    output_dir = Path(args.analyze_existing_run)
    rebuilt = rebuild_diagnostics(output_dir, config=_config_from_args(args))
    summary = build_observer_summary(
        windows=rebuilt["windows"],
        snapshots=rebuilt["snapshots"],
        signals=rebuilt["signals"],
        markouts=rebuilt["markouts"],
        early_window_extremes=rebuilt["early_window_extremes"],
        near_misses=rebuilt["near_misses"],
        k_diagnostics=rebuilt.get("k_diagnostics"),
    )
    Crypto5MStore(output_dir).write_summary(summary)
    print_console_summary(summary)
    print(f"Rebuilt diagnostics under: {output_dir}")
    return 0


async def _run_live(args: argparse.Namespace, window: Any, clob: ClobOrderBookClient, price_tracker: PriceToBeatTracker) -> int:
    output_dir = Path(args.output_dir)
    store = Crypto5MStore(output_dir)
    windows = [window]
    snapshots = []
    signals = []
    markouts = []
    emitted_windows: set[str] = set()
    runtime_warnings: list[str] = []
    active_markout_trackers: list[SignalMarkoutTracker] = []
    store.write_window(window)
    k_manager = KCaptureManager(observer_started_ms=price_tracker.state.observer_started_ms)
    k_manager.track_window(window, discovered_ms=price_tracker.state.observer_started_ms)
    k_manager.track_next_window_start(window.end_ts, end_ts=(window.end_ts + 300) if window.end_ts is not None else None, now_ms=price_tracker.state.observer_started_ms)
    rtds = RTDSCollector(sample_path=store.rtds_ticks_sample_path, sample_limit=args.rtds_sample_limit) if args.use_rtds else None
    rtds_task = asyncio.create_task(_consume_rtds(rtds, k_manager, args.duration_minutes * 60.0)) if rtds else None
    deadline = time.monotonic() + max(0.0, args.duration_minutes * 60.0)
    try:
        while time.monotonic() < deadline:
            now_epoch = time.time()
            if window.end_ts is not None:
                k_manager.track_next_window_start(window.end_ts, end_ts=window.end_ts + 300, now_ms=int(time.time() * 1000))
            if window.end_ts is not None and now_epoch > window.end_ts + 1:
                try:
                    next_window = discover_btc_5m_window(gamma_client=GammaClient(args.gamma_base_url))
                    if next_window.market_slug != window.market_slug:
                        window = next_window
                        windows.append(window)
                        store.write_window(window)
                        k_manager.track_window(window, discovered_ms=int(time.time() * 1000))
                        k_manager.track_next_window_start(window.end_ts, end_ts=window.end_ts + 300 if window.end_ts is not None else None, now_ms=int(time.time() * 1000))
                        print(f"Rolled to BTC 5m window: {window.market_slug}")
                except Exception as exc:
                    logging.warning("Could not roll BTC 5m window yet: %s", exc)
            try:
                snapshot = fetch_market_snapshot(window, client=clob)
            except Exception as exc:
                warning = f"orderbook_fetch_failed:{type(exc).__name__}"
                runtime_warnings.append(warning)
                logging.warning("Could not fetch BTC 5m orderbook snapshot for %s: %s", window.market_slug, exc)
                await asyncio.sleep(max(0.05, float(args.poll_orderbook_seconds)))
                continue
            _annotate_snapshot_prices(snapshot, window, k_manager, rtds)
            snapshots.append(snapshot)
            store.write_snapshot(snapshot)
            price_state = k_manager.price_state_for_window(window, now_ms=snapshot.ts_ms)
            signal = detect_early_overreaction(snapshot, window_start_ts=window.start_ts, window_end_ts=window.end_ts, price_state=price_state, config=_config_from_args(args), emitted_window_keys=emitted_windows)
            if signal is not None:
                print(f"SIGNAL {signal.signal_id}: favored={signal.favored_outcome} mid={signal.favored_mid:.3f}; underdog={signal.underdog_outcome} ask={signal.underdog_ask}")
                signals.append(signal)
                store.write_signal(signal)
                active_markout_trackers.append(SignalMarkoutTracker(signal, window_end_ts=window.end_ts))
            for tracker in active_markout_trackers:
                if tracker.signal.market_slug != snapshot.market_slug:
                    continue
                markout = tracker.update(snapshot)
                if markout not in markouts:
                    markouts.append(markout)
            await asyncio.sleep(max(0.05, float(args.poll_orderbook_seconds)))
    finally:
        if rtds_task is not None:
            rtds_task.cancel()
            try:
                await rtds_task
            except asyncio.CancelledError:
                pass
    for markout in markouts:
        store.write_markout(markout)
    extremes = build_early_window_extremes(windows, snapshots)
    near_misses = build_near_misses(extremes, config=_config_from_args(args))
    k_diagnostics = k_manager.diagnostics_for_windows(windows, now_ms=int(time.time() * 1000))
    if rtds is not None and rtds.stats.chainlink_parse_errors and not rtds.stats.chainlink_ticks_parsed:
        for row in k_diagnostics:
            if not row.valid_k:
                row.parse_error = True
                row.chainlink_parse_errors = rtds.stats.chainlink_parse_errors
                row.k_status = "parse_error"
    store.write_early_window_extremes(extremes)
    store.write_near_misses(near_misses)
    store.write_k_diagnostics(k_diagnostics)
    summary = build_observer_summary(windows=windows, snapshots=snapshots, signals=signals, markouts=markouts, rtds_warnings=(runtime_warnings + (rtds.warnings + rtds.latest.warnings if rtds else [])), early_window_extremes=extremes, near_misses=near_misses, k_diagnostics=k_diagnostics, rtds_stats=(rtds.stats if rtds else None))
    store.write_summary(summary)
    print_console_summary(summary)
    print(f"Artifacts written under: {output_dir}")
    return 0


def _annotate_snapshot_prices(snapshot: Any, window: Any, k_manager: KCaptureManager, rtds: RTDSCollector | None) -> None:
    state = k_manager.price_state_for_window(window, now_ms=snapshot.ts_ms)
    diag = k_manager.diagnostic_for_window(window, now_ms=snapshot.ts_ms)
    snapshot.price_to_beat = state.k_price
    snapshot.price_to_beat_status = diag.k_status
    snapshot.btc_distance_bps = state.btc_distance_bps
    if rtds is None:
        return
    if rtds.latest.chainlink_btc_usd is not None:
        tick = rtds.latest.chainlink_btc_usd
        snapshot.chainlink_btc = tick.value
        snapshot.chainlink_ts_source = tick.timestamp_ms
        snapshot.chainlink_ts_recv = tick.received_ms
    if rtds.latest.binance_btcusdt is not None:
        tick = rtds.latest.binance_btcusdt
        snapshot.binance_btc = tick.value
        snapshot.binance_ts_source = tick.timestamp_ms
        snapshot.binance_ts_recv = tick.received_ms


async def _consume_rtds(rtds: RTDSCollector, k_manager: KCaptureManager, duration_seconds: float) -> None:
    async for tick in rtds.ticks(max_duration_seconds=duration_seconds):
        if tick.source == "chainlink" and tick.symbol == "btc/usd":
            k_manager.ingest_tick(tick)



def _print_discovery(window: Any, snapshot: Any, tracker: PriceToBeatTracker) -> None:
    print("BTC 5m discovery")
    print(f"  selected slug: {window.market_slug}")
    print(f"  conditionId:   {window.condition_id}")
    print(f"  Up token ID:   {window.up_token_id}")
    print(f"  Down token ID: {window.down_token_id}")
    print(f"  Up bid/ask/mid:   {snapshot.up.best_bid} / {snapshot.up.best_ask} / {snapshot.up.mid}")
    print(f"  Down bid/ask/mid: {snapshot.down.best_bid} / {snapshot.down.best_ask} / {snapshot.down.mid}")
    print(f"  sanity up_mid+down_mid: {snapshot.synthetic_mid_sum}")
    print(f"  sanity warnings: {len(snapshot.warnings)}")
    for warning in snapshot.warnings[:10]:
        print(f"    - {warning}")
    if tracker.state.k_price is None:
        status = "missing_open_tick" if tracker.state.missing_open_tick else "waiting_for_chainlink_open_tick"
        print(f"  K availability: {status}")
    else:
        print(f"  K availability: K={tracker.state.k_price} at {tracker.state.k_timestamp_ms}")


if __name__ == "__main__":
    raise SystemExit(main())
