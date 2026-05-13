"""Chainlink K/open-price capture for BTC 5m windows.

Research-only: tracks observed public RTDS ticks and never fabricates K.
"""
from __future__ import annotations

import math
import time
from typing import Any

from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, KCaptureDiagnostic, PriceTick, PriceToBeatState


class KCaptureManager:
    def __init__(self, *, observer_started_ms: int | None = None) -> None:
        self.observer_started_ms = int(observer_started_ms if observer_started_ms is not None else time.time() * 1000)
        self._by_start_ms: dict[int, KCaptureDiagnostic] = {}
        self._observed_order: list[int] = []
        self.latest_chainlink: PriceTick | None = None

    def track_window(self, window: BTC5MMarketWindow, *, discovered_ms: int | None = None) -> KCaptureDiagnostic:
        start_ms = _window_start_ms(window)
        now = int(discovered_ms if discovered_ms is not None else time.time() * 1000)
        diag = self._by_start_ms.get(start_ms)
        if diag is None:
            diag = self._new_diag(
                start_ms=start_ms,
                end_ts=window.end_ts,
                window_slug=window.market_slug,
                condition_id=window.condition_id,
                tracked_from_ms=now,
            )
            self._by_start_ms[start_ms] = diag
        else:
            diag.window_slug = window.market_slug or diag.window_slug
            diag.condition_id = window.condition_id or diag.condition_id
            diag.end_ts = window.end_ts if window.end_ts is not None else diag.end_ts
            diag.not_tracked = False
        if start_ms not in self._observed_order:
            self._observed_order.append(start_ms)
        self._refresh_status(diag, now_ms=now)
        return diag

    def track_next_window_start(self, start_ts: int | None, *, end_ts: int | None = None, now_ms: int | None = None) -> KCaptureDiagnostic | None:
        if start_ts is None:
            return None
        start_ms = int(start_ts) * 1000
        now = int(now_ms if now_ms is not None else time.time() * 1000)
        diag = self._by_start_ms.get(start_ms)
        if diag is None:
            diag = self._new_diag(
                start_ms=start_ms,
                end_ts=end_ts,
                window_slug=f"btc-updown-5m-{int(start_ts)}",
                condition_id="",
                tracked_from_ms=now,
            )
            self._by_start_ms[start_ms] = diag
        self._refresh_status(diag, now_ms=now)
        return diag

    def ingest_tick(self, tick: PriceTick) -> None:
        if tick.source != "chainlink" or tick.symbol.lower() != "btc/usd":
            return
        self.latest_chainlink = tick
        recv_ms = tick.received_ms if tick.received_ms is not None else int(time.time() * 1000)
        for diag in self._by_start_ms.values():
            if diag.tracked_from_ms is not None and recv_ms < diag.tracked_from_ms:
                continue
            diag.chainlink_ticks_seen += 1
            if diag.first_chainlink_tick_source_ts is None:
                diag.first_chainlink_tick_source_ts = tick.timestamp_ms
                diag.first_chainlink_tick_recv_ts = recv_ms
            diag.last_chainlink_tick_source_ts = tick.timestamp_ms
            diag.last_chainlink_tick_recv_ts = recv_ms
            start_ms = _diag_start_ms(diag)
            if diag.price_to_beat is None and not diag.late_discovery and tick.timestamp_ms >= start_ms:
                diag.price_to_beat = tick.value
                diag.k_source_ts_ms = tick.timestamp_ms
                diag.k_recv_ts_ms = recv_ms
            self._refresh_status(diag, now_ms=recv_ms)

    def record_chainlink_parse_error(self, *, recv_ms: int | None = None) -> None:
        now = int(recv_ms if recv_ms is not None else time.time() * 1000)
        for diag in self._by_start_ms.values():
            if diag.tracked_from_ms is None or now >= diag.tracked_from_ms:
                diag.chainlink_parse_errors += 1
                self._refresh_status(diag, now_ms=now)

    def diagnostic_for_window(self, window: BTC5MMarketWindow, *, now_ms: int | None = None) -> KCaptureDiagnostic:
        start_ms = _window_start_ms(window)
        diag = self._by_start_ms.get(start_ms)
        if diag is None:
            return KCaptureDiagnostic(window.market_slug, window.condition_id, window.start_ts, window.end_ts, k_status="not_tracked", not_tracked=True)
        diag.window_slug = window.market_slug or diag.window_slug
        diag.condition_id = window.condition_id or diag.condition_id
        diag.end_ts = window.end_ts if window.end_ts is not None else diag.end_ts
        self._refresh_status(diag, now_ms=now_ms)
        return diag

    def diagnostics_for_windows(self, windows: list[BTC5MMarketWindow], *, now_ms: int | None = None) -> list[KCaptureDiagnostic]:
        return [self.diagnostic_for_window(window, now_ms=now_ms) for window in windows]

    def price_state_for_window(self, window: BTC5MMarketWindow, *, now_ms: int | None = None) -> PriceToBeatState:
        diag = self.diagnostic_for_window(window, now_ms=now_ms)
        start_ms = _window_start_ms(window)
        state = PriceToBeatState(window_start_ms=start_ms, observer_started_ms=diag.tracked_from_ms or self.observer_started_ms)
        state.k_price = diag.price_to_beat
        state.k_timestamp_ms = diag.k_source_ts_ms
        state.missing_open_tick = bool(diag.missing_open_tick)
        if self.latest_chainlink is not None:
            state.current_price = self.latest_chainlink.value
            state.current_timestamp_ms = self.latest_chainlink.timestamp_ms
        if state.k_price is not None and state.current_price is not None and state.k_price > 0 and state.current_price > 0:
            state.btc_distance_bps = 10000.0 * math.log(state.current_price / state.k_price)
        state.warnings.extend(diag.notes)
        return state

    def _new_diag(self, *, start_ms: int, end_ts: int | None, window_slug: str, condition_id: str, tracked_from_ms: int) -> KCaptureDiagnostic:
        late = tracked_from_ms > start_ms
        diag = KCaptureDiagnostic(
            window_slug=window_slug,
            condition_id=condition_id,
            start_ts=int(start_ms / 1000),
            end_ts=end_ts,
            tracked_from_ms=tracked_from_ms,
            late_discovery=late,
            missing_open_tick=late,
            not_tracked=False,
            pending_next_window=tracked_from_ms < start_ms,
            k_status="pending_next_window" if tracked_from_ms < start_ms else "late_discovery" if late else "no_chainlink_ticks",
        )
        if late:
            diag.notes.append("window discovered/tracked after start; K will not be fabricated")
        return diag

    def _refresh_status(self, diag: KCaptureDiagnostic, *, now_ms: int | None = None) -> None:
        now = int(now_ms if now_ms is not None else time.time() * 1000)
        start_ms = _diag_start_ms(diag)
        diag.valid_k = diag.price_to_beat is not None
        diag.parse_error = diag.chainlink_parse_errors > 0
        diag.pending_next_window = not diag.valid_k and now < start_ms
        diag.no_chainlink_ticks = not diag.valid_k and diag.chainlink_ticks_seen == 0 and not diag.pending_next_window and not diag.late_discovery and not diag.parse_error
        diag.missing_open_tick = not diag.valid_k and not diag.pending_next_window and (diag.late_discovery or diag.chainlink_ticks_seen > 0)
        if diag.valid_k:
            diag.k_status = "valid_k"
        elif diag.pending_next_window:
            diag.k_status = "pending_next_window"
        elif diag.late_discovery:
            diag.k_status = "late_discovery"
        elif diag.parse_error and diag.chainlink_ticks_seen == 0:
            diag.k_status = "parse_error"
        elif diag.no_chainlink_ticks:
            diag.k_status = "no_chainlink_ticks"
        else:
            diag.k_status = "missing_open_tick"


def _window_start_ms(window: BTC5MMarketWindow) -> int:
    if window.start_ts is not None:
        return int(window.start_ts) * 1000
    return int(time.time() // 300 * 300) * 1000


def _diag_start_ms(diag: KCaptureDiagnostic) -> int:
    if diag.start_ts is not None:
        return int(diag.start_ts) * 1000
    return 0
