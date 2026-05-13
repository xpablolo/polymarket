from __future__ import annotations

import json
from pathlib import Path

import pytest

from pm_sports.research.crypto_5m.diagnostics import (
    build_early_window_extremes,
    build_near_misses,
    build_threshold_sweep,
    rebuild_diagnostics,
)
from pm_sports.research.crypto_5m.overreaction import OverreactionConfig
from pm_sports.research.crypto_5m.reports import build_observer_summary
from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, MarketSnapshot, NormalizedOrderBook
from pm_sports.research.crypto_5m.store import Crypto5MStore


def _window(slug: str = "btc-updown-5m-1000") -> BTC5MMarketWindow:
    return BTC5MMarketWindow(
        event_slug=slug,
        market_slug=slug,
        condition_id="cond",
        start_ts=1000,
        end_ts=1300,
        up_token_id="up-token",
        down_token_id="down-token",
    )


def _book(token: str, bid: float, ask: float, *, top_ask_size: float = 10.0) -> NormalizedOrderBook:
    return NormalizedOrderBook(token_id=token, best_bid=bid, best_ask=ask, mid=(bid + ask) / 2.0, spread=ask - bid, top_ask_size=top_ask_size)


def _snap(seconds: float, up_bid: float, up_ask: float, down_bid: float, down_ask: float, slug: str = "btc-updown-5m-1000") -> MarketSnapshot:
    up = _book("up-token", up_bid, up_ask)
    down = _book("down-token", down_bid, down_ask)
    return MarketSnapshot(
        event_slug=slug,
        market_slug=slug,
        condition_id="cond",
        ts_ms=int((1000 + seconds) * 1000),
        up=up,
        down=down,
        synthetic_mid_sum=(up.mid or 0) + (down.mid or 0),
    )


def test_early_window_extremes_picks_max_favored_mid_and_up_side() -> None:
    rows = build_early_window_extremes([_window()], [_snap(5, 0.55, 0.57, 0.43, 0.45), _snap(20, 0.81, 0.83, 0.18, 0.20), _snap(40, 0.72, 0.74, 0.26, 0.28)])
    row = rows[0]
    assert row.max_favored_mid_0_60s == pytest.approx(0.82)
    assert row.favored_side_at_max_0_60s == "Up"
    assert row.underdog_side_at_max == "Down"


def test_early_window_extremes_picks_down_side() -> None:
    row = build_early_window_extremes([_window()], [_snap(10, 0.22, 0.24, 0.76, 0.78)])[0]
    assert row.favored_side_at_max_0_60s == "Down"
    assert row.underdog_side_at_max == "Up"


def test_recovery_uses_underdog_bid_not_mid_and_reach_seconds() -> None:
    snaps = [
        _snap(10, 0.81, 0.83, 0.20, 0.22),  # Down underdog bid=.20 mid=.21
        _snap(12, 0.74, 0.76, 0.28, 0.40),  # mid .34 but bid below .30; must NOT count .30 yet
        _snap(15, 0.68, 0.70, 0.30, 0.32),
        _snap(18, 0.60, 0.62, 0.36, 0.38),
        _snap(25, 0.55, 0.57, 0.41, 0.43),
    ]
    row = build_early_window_extremes([_window()], snaps)[0]
    assert row.reached_030_after_max is True
    assert row.reached_035_after_max is True
    assert row.reached_040_after_max is True
    assert row.seconds_to_reach_030 == 5.0
    assert row.seconds_to_reach_035 == 8.0
    assert row.seconds_to_reach_040 == 15.0
    assert row.recovered_plus_05c_after_max is True
    assert row.recovered_plus_10c_after_max is True


def test_threshold_sweep_counts_crossed_windows_and_zero_windows() -> None:
    w1 = _window("btc-updown-5m-1000")
    w2 = _window("btc-updown-5m-1300")
    w2.start_ts = 1300
    w2.end_ts = 1600
    s1 = _snap(10, 0.76, 0.78, 0.22, 0.24, slug=w1.market_slug)
    s2 = MarketSnapshot(w2.event_slug, w2.market_slug, w2.condition_id, int((1300 + 10) * 1000), _book("up", 0.60, 0.62), _book("down", 0.38, 0.40))
    extremes = build_early_window_extremes([w1, w2], [s1, s2])
    sweep = build_threshold_sweep(extremes)
    assert sweep["0.70"]["windows_crossed"] == 1
    assert sweep["0.75"]["windows_crossed"] == 1
    assert sweep["0.80"]["windows_crossed"] == 0
    assert build_threshold_sweep([])["0.70"]["windows_crossed"] == 0


def test_near_miss_blocking_reasons() -> None:
    low = build_early_window_extremes([_window()], [_snap(10, 0.62, 0.64, 0.36, 0.38)])[0]
    reasons = build_near_misses([low], thresholds=[0.70])[0].blocking_reasons
    assert "favored_mid_below_threshold" in reasons

    high_ask = build_early_window_extremes([_window()], [_snap(10, 0.80, 0.82, 0.28, 0.34)])[0]
    reasons = build_near_misses([high_ask], thresholds=[0.70])[0].blocking_reasons
    assert "underdog_ask_above_max" in reasons

    wide = build_early_window_extremes([_window()], [_snap(10, 0.80, 0.82, 0.16, 0.24)])[0]
    reasons = build_near_misses([wide], thresholds=[0.70], config=OverreactionConfig(max_underdog_spread=0.06))[0].blocking_reasons
    assert "spread_too_wide" in reasons


def test_missing_k_reported_but_does_not_break_diagnostics() -> None:
    row = build_early_window_extremes([_window()], [_snap(10, 0.80, 0.82, 0.18, 0.20)])[0]
    assert row.valid_k is False
    assert row.price_to_beat is None
    near = build_near_misses([row], thresholds=[0.70])[0]
    assert near.would_pass_k_available_filter is True
    assert "missing_k_report_only" in near.blocking_reasons
    summary = build_observer_summary(windows=[_window()], snapshots=[_snap(10, 0.80, 0.82, 0.18, 0.20)], signals=[], markouts=[])
    assert summary["windows_with_valid_k"] == 0
    assert summary["windows_missing_open_tick"] == 0


def test_k_summary_and_btc_distance_only_when_k_exists() -> None:
    snap = _snap(10, 0.80, 0.82, 0.18, 0.20)
    snap.price_to_beat_status = "missing_open_tick"
    snap.chainlink_btc = 100.0
    assert build_early_window_extremes([_window()], [snap])[0].btc_distance_bps_at_max is None
    summary = build_observer_summary(windows=[_window()], snapshots=[snap], signals=[], markouts=[])
    assert summary["windows_missing_open_tick"] == 1

    snap2 = _snap(10, 0.80, 0.82, 0.18, 0.20)
    snap2.price_to_beat = 100.0
    snap2.price_to_beat_status = "valid"
    snap2.chainlink_btc = 101.0
    row = build_early_window_extremes([_window()], [snap2])[0]
    assert row.valid_k is True
    assert row.btc_distance_bps_at_max is not None


def test_replay_from_snapshots_rebuilds_report_from_fixture(tmp_path: Path) -> None:
    store = Crypto5MStore(tmp_path)
    window = _window()
    snap = _snap(10, 0.76, 0.78, 0.22, 0.24)
    store.write_window(window)
    store.write_snapshot(snap)
    rebuilt = rebuild_diagnostics(tmp_path)
    summary = build_observer_summary(windows=rebuilt["windows"], snapshots=rebuilt["snapshots"], signals=[], markouts=[], early_window_extremes=rebuilt["early_window_extremes"], near_misses=rebuilt["near_misses"])
    store.write_summary(summary)
    assert (tmp_path / "early_window_extremes.csv").exists()
    assert (tmp_path / "near_misses.csv").exists()
    assert (tmp_path / "observer_summary.json").exists()
    data = json.loads((tmp_path / "observer_summary.json").read_text())
    assert "threshold_sweep" in data
