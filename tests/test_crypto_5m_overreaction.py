from __future__ import annotations

from pm_sports.research.crypto_5m.overreaction import OverreactionConfig, SignalMarkoutTracker, detect_early_overreaction, summarize_markout_from_snapshots
from pm_sports.research.crypto_5m.schemas import MarketSnapshot, NormalizedOrderBook, OverreactionSignal, PriceToBeatState


def ob(token, bid, ask, bid_size=10, ask_size=10):
    return NormalizedOrderBook(token, best_bid=bid, best_ask=ask, mid=(bid + ask) / 2 if bid is not None and ask is not None else None, spread=(ask - bid) if bid is not None and ask is not None else None, top_bid_size=bid_size, top_ask_size=ask_size)


def snapshot(ts_ms, up=None, down=None):
    return MarketSnapshot("event", "btc-updown-5m-1000", "0xcond", ts_ms, up or ob("UP", 0.82, 0.84), down or ob("DOWN", 0.18, 0.22), synthetic_mid_sum=1.03)


def test_detects_early_overreaction_defaults_and_one_signal_per_window():
    state = PriceToBeatState(window_start_ms=1_000_000, observer_started_ms=999_000, k_price=100.0, current_price=101.0, btc_distance_bps=99.5)
    emitted = set()
    signal = detect_early_overreaction(snapshot(1_010_000), window_start_ts=1000, window_end_ts=1300, price_state=state, emitted_window_keys=emitted)
    assert signal is not None
    assert signal.favored_outcome == "Up"
    assert signal.underdog_outcome == "Down"
    assert signal.underdog_ask == 0.22
    assert signal.k_price == 100.0
    assert "btc-updown-5m-1000" in emitted
    assert detect_early_overreaction(snapshot(1_011_000), window_start_ts=1000, window_end_ts=1300, emitted_window_keys=emitted) is None


def test_filters_time_thresholds_favored_mid_underdog_ask_spread_size():
    assert detect_early_overreaction(snapshot(1_007_000), window_start_ts=1000, window_end_ts=1300) is None
    assert detect_early_overreaction(snapshot(1_061_000), window_start_ts=1000, window_end_ts=1300) is None
    assert detect_early_overreaction(snapshot(1_010_000), window_start_ts=1000, window_end_ts=1249) is None
    assert detect_early_overreaction(snapshot(1_010_000, up=ob("UP", 0.75, 0.79)), window_start_ts=1000, window_end_ts=1300) is None
    assert detect_early_overreaction(snapshot(1_010_000, down=ob("DOWN", 0.18, 0.26)), window_start_ts=1000, window_end_ts=1300) is None
    assert detect_early_overreaction(snapshot(1_010_000, down=ob("DOWN", 0.10, 0.20)), window_start_ts=1000, window_end_ts=1300) is None
    assert detect_early_overreaction(snapshot(1_010_000, down=ob("DOWN", 0.18, 0.22, ask_size=0.5)), window_start_ts=1000, window_end_ts=1300) is None


def test_can_detect_down_favored_up_underdog():
    signal = detect_early_overreaction(snapshot(1_010_000, up=ob("UP", 0.15, 0.20), down=ob("DOWN", 0.82, 0.84)), window_start_ts=1000, window_end_ts=1300)
    assert signal is not None
    assert signal.favored_outcome == "Down"
    assert signal.underdog_outcome == "Up"


def make_signal():
    return OverreactionSignal("sig", "event", "market", "0xcond", 1_010_000, 10, 290, "Up", "UP", 0.83, "Down", "DOWN", 0.18, 0.22, 0.20, 0.04, 10, 0.83, 0.20)


def test_markouts_track_horizons_thresholds_recovery_worst_final_and_30s_to_end():
    signal = make_signal()
    tracker = SignalMarkoutTracker(signal, window_end_ts=1300)
    tracker.update(MarketSnapshot("event", "market", "0xcond", 1_015_000, ob("UP", 0.80, 0.82), ob("DOWN", 0.24, 0.26)))
    tracker.update(MarketSnapshot("event", "market", "0xcond", 1_020_000, ob("UP", 0.75, 0.77), ob("DOWN", 0.31, 0.33)))
    tracker.update(MarketSnapshot("event", "market", "0xcond", 1_040_000, ob("UP", 0.70, 0.72), ob("DOWN", 0.29, 0.31)))
    tracker.update(MarketSnapshot("event", "market", "0xcond", 1_295_000, ob("UP", 0.50, 0.52), ob("DOWN", 0.50, 0.52)))
    m = tracker.markout
    assert m.bid_after_5s == 0.24
    assert m.bid_after_10s == 0.31
    assert m.bid_after_30s == 0.29
    assert m.max_bid_before_end == 0.50
    assert m.max_bid_before_30s_to_end == 0.31
    assert m.reached_30 is True
    assert m.reached_50 is True
    assert m.recovered_05 is True
    assert m.recovered_10 is True
    assert m.worst_bid == 0.18
    assert m.final_bid == 0.50


def test_summarize_markout_from_snapshots_wrapper():
    signal = make_signal()
    m = summarize_markout_from_snapshots(signal, [MarketSnapshot("event", "market", "0xcond", 1_015_000, ob("UP", 0.8, 0.82), ob("DOWN", 0.23, 0.25))])
    assert m.bid_after_5s == 0.23
