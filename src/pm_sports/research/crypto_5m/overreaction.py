"""Early-overreaction signal detection and markouts for BTC 5m research."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from pm_sports.research.crypto_5m.schemas import MarketSnapshot, NormalizedOrderBook, OverreactionSignal, PriceToBeatState, SignalMarkout


@dataclass(frozen=True, slots=True)
class OverreactionConfig:
    min_seconds_from_start: float = 8.0
    max_seconds_from_start: float = 60.0
    min_time_remaining: float = 240.0
    favored_mid_threshold: float = 0.80
    underdog_ask_max: float = 0.25
    max_underdog_spread: float = 0.06
    min_top_ask_size: float = 1.0
    one_signal_per_window: bool = True


def detect_early_overreaction(snapshot: MarketSnapshot, *, window_start_ts: int | None = None, window_end_ts: int | None = None, price_state: PriceToBeatState | None = None, config: OverreactionConfig | None = None, emitted_window_keys: set[str] | None = None) -> OverreactionSignal | None:
    cfg = config or OverreactionConfig()
    if cfg.one_signal_per_window and emitted_window_keys is not None and snapshot.market_slug in emitted_window_keys:
        return None
    if window_start_ts is None:
        return None
    now_s = snapshot.ts_ms / 1000.0
    seconds_from_start = now_s - float(window_start_ts)
    if seconds_from_start < cfg.min_seconds_from_start or seconds_from_start > cfg.max_seconds_from_start:
        return None
    if window_end_ts is not None and (float(window_end_ts) - now_s) < cfg.min_time_remaining:
        return None
    favored_name, favored_book, underdog_name, underdog_book = _favored_underdog(snapshot)
    if favored_book is None or underdog_book is None or favored_book.mid is None:
        return None
    if favored_book.mid < cfg.favored_mid_threshold:
        return None
    if underdog_book.best_ask is None or underdog_book.best_ask > cfg.underdog_ask_max:
        return None
    if underdog_book.spread is None or underdog_book.spread > cfg.max_underdog_spread:
        return None
    if underdog_book.top_ask_size is None or underdog_book.top_ask_size < cfg.min_top_ask_size:
        return None
    signal_id = f"{snapshot.market_slug}:{int(snapshot.ts_ms)}:{underdog_name.lower()}"
    warnings = list(snapshot.warnings)
    if price_state is not None:
        warnings.extend(price_state.warnings)
    signal = OverreactionSignal(
        signal_id=signal_id,
        event_slug=snapshot.event_slug,
        market_slug=snapshot.market_slug,
        condition_id=snapshot.condition_id,
        signal_ts_ms=snapshot.ts_ms,
        seconds_from_start=seconds_from_start,
        time_remaining_seconds=(float(window_end_ts) - now_s) if window_end_ts is not None else float("nan"),
        favored_outcome=favored_name,
        favored_token_id=favored_book.token_id,
        favored_mid=favored_book.mid,
        underdog_outcome=underdog_name,
        underdog_token_id=underdog_book.token_id,
        underdog_bid=underdog_book.best_bid,
        underdog_ask=underdog_book.best_ask,
        underdog_mid=underdog_book.mid,
        underdog_spread=underdog_book.spread,
        underdog_top_ask_size=underdog_book.top_ask_size,
        up_mid=snapshot.up.mid,
        down_mid=snapshot.down.mid,
        k_price=price_state.k_price if price_state is not None else None,
        btc_price=price_state.current_price if price_state is not None else None,
        btc_distance_bps=price_state.btc_distance_bps if price_state is not None else None,
        warnings=warnings,
    )
    if cfg.one_signal_per_window and emitted_window_keys is not None:
        emitted_window_keys.add(snapshot.market_slug)
    return signal


class SignalMarkoutTracker:
    HORIZONS = (5, 10, 30, 60, 120)

    def __init__(self, signal: OverreactionSignal, *, window_end_ts: int | None = None) -> None:
        self.signal = signal
        self.window_end_ms = window_end_ts * 1000 if window_end_ts is not None else None
        self.markout = SignalMarkout(signal.signal_id, signal.market_slug, signal.underdog_outcome, signal.underdog_token_id, signal.signal_ts_ms, signal.underdog_bid, worst_bid=signal.underdog_bid, max_bid_before_end=signal.underdog_bid, max_bid_before_30s_to_end=signal.underdog_bid if self.window_end_ms is None or signal.signal_ts_ms <= self.window_end_ms - 30_000 else None)

    def update(self, snapshot: MarketSnapshot) -> SignalMarkout:
        book = snapshot.up if self.signal.underdog_outcome == "Up" else snapshot.down
        bid = book.best_bid
        if bid is None:
            self.markout.warnings.append(f"missing underdog bid at {snapshot.ts_ms}")
            return self.markout
        elapsed_s = (snapshot.ts_ms - self.signal.signal_ts_ms) / 1000.0
        for horizon in self.HORIZONS:
            field_name = f"bid_after_{horizon}s"
            if getattr(self.markout, field_name) is None and elapsed_s >= horizon:
                setattr(self.markout, field_name, bid)
        self.markout.max_bid_before_end = _max_optional(self.markout.max_bid_before_end, bid)
        if self.window_end_ms is None or snapshot.ts_ms <= self.window_end_ms - 30_000:
            self.markout.max_bid_before_30s_to_end = _max_optional(self.markout.max_bid_before_30s_to_end, bid)
        self.markout.worst_bid = _min_optional(self.markout.worst_bid, bid)
        self.markout.final_bid = bid
        self.markout.reached_30 = self.markout.reached_30 or bid >= 0.30
        self.markout.reached_35 = self.markout.reached_35 or bid >= 0.35
        self.markout.reached_40 = self.markout.reached_40 or bid >= 0.40
        self.markout.reached_45 = self.markout.reached_45 or bid >= 0.45
        self.markout.reached_50 = self.markout.reached_50 or bid >= 0.50
        if self.signal.underdog_bid is not None:
            self.markout.recovered_05 = self.markout.recovered_05 or bid >= self.signal.underdog_bid + 0.05
            self.markout.recovered_10 = self.markout.recovered_10 or bid >= self.signal.underdog_bid + 0.10
        return self.markout


def summarize_markout_from_snapshots(signal: OverreactionSignal, snapshots: Iterable[MarketSnapshot], *, window_end_ts: int | None = None) -> SignalMarkout:
    tracker = SignalMarkoutTracker(signal, window_end_ts=window_end_ts)
    for snapshot in snapshots:
        if snapshot.ts_ms >= signal.signal_ts_ms:
            tracker.update(snapshot)
    return tracker.markout


def _favored_underdog(snapshot: MarketSnapshot) -> tuple[str, NormalizedOrderBook | None, str, NormalizedOrderBook | None]:
    up_mid = snapshot.up.mid
    down_mid = snapshot.down.mid
    if up_mid is None and down_mid is None:
        return "", None, "", None
    if down_mid is None or (up_mid is not None and up_mid >= down_mid):
        return "Up", snapshot.up, "Down", snapshot.down
    return "Down", snapshot.down, "Up", snapshot.up


def _max_optional(a: float | None, b: float) -> float:
    return b if a is None else max(a, b)


def _min_optional(a: float | None, b: float) -> float:
    return b if a is None else min(a, b)
