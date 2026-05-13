"""Price-to-beat capture for BTC 5m windows from Chainlink RTDS ticks."""
from __future__ import annotations

import math
import time
from typing import Any

from pm_sports.research.crypto_5m.rtds import price_tick_from_message as _rtds_price_tick_from_message
from pm_sports.research.crypto_5m.schemas import PriceTick, PriceToBeatState


class PriceToBeatTracker:
    """Capture first Chainlink BTC/USD tick >= window start as K; never fake late K."""

    def __init__(self, *, window_start_ms: int, observer_started_ms: int | None = None, frontend_price_to_beat: float | None = None) -> None:
        observer_started = observer_started_ms if observer_started_ms is not None else int(time.time() * 1000)
        self.state = PriceToBeatState(int(window_start_ms), int(observer_started), frontend_price_to_beat=frontend_price_to_beat, missing_open_tick=int(observer_started) > int(window_start_ms))
        if self.state.missing_open_tick:
            self.state.warnings.append("observer started after window_start_ms; missing_open_tick, K not fabricated")

    def ingest_tick(self, tick: PriceTick | dict[str, Any]) -> PriceToBeatState:
        parsed = tick if isinstance(tick, PriceTick) else price_tick_from_message(tick)
        if parsed is None or parsed.source != "chainlink" or parsed.symbol.lower() != "btc/usd":
            return self.state
        self.state.current_price = parsed.value
        self.state.current_timestamp_ms = parsed.timestamp_ms
        if self.state.k_price is None and not self.state.missing_open_tick and parsed.timestamp_ms >= self.state.window_start_ms:
            self.state.k_price = parsed.value
            self.state.k_timestamp_ms = parsed.timestamp_ms
            if self.state.frontend_price_to_beat is not None:
                self.state.frontend_diff = parsed.value - self.state.frontend_price_to_beat
        self._update_distance()
        return self.state

    def update_current_price(self, value: float, timestamp_ms: int | None = None) -> PriceToBeatState:
        self.state.current_price = float(value)
        self.state.current_timestamp_ms = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
        self._update_distance()
        return self.state

    def _update_distance(self) -> None:
        if self.state.k_price is None or self.state.current_price is None:
            self.state.btc_distance_bps = None
            return
        if self.state.k_price <= 0 or self.state.current_price <= 0:
            self.state.warnings.append("non-positive K/current price; distance not computed")
            self.state.btc_distance_bps = None
            return
        self.state.btc_distance_bps = 10000.0 * math.log(self.state.current_price / self.state.k_price)


def price_tick_from_message(message: dict[str, Any]) -> PriceTick | None:
    return _rtds_price_tick_from_message(message)
