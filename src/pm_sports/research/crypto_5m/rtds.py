"""Minimal RTDS collector for public BTC crypto price topics.

Research-only: public websocket reads, raw sample logging, no auth, no wallet.
"""
from __future__ import annotations

import asyncio
import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Iterable

from pm_sports.clients.polymarket_ws import PolymarketMarketWS
from pm_sports.research.crypto_5m.schemas import PriceTick

RTDS_URL = "wss://ws-live-data.polymarket.com"


def btc_rtds_subscription_payload() -> dict[str, Any]:
    return {
        "action": "subscribe",
        "subscriptions": [
            {"topic": "crypto_prices_chainlink", "type": "*", "filters": ""},
            {"topic": "crypto_prices", "type": "update"},
        ],
    }


@dataclass(slots=True)
class RTDSStats:
    chainlink_ticks_received: int = 0
    chainlink_ticks_parsed: int = 0
    chainlink_parse_errors: int = 0
    first_chainlink_tick_ts: int | None = None
    last_chainlink_tick_ts: int | None = None
    chainlink_tick_intervals_seconds: list[float] = field(default_factory=list)

    def record_chainlink_tick(self, tick: PriceTick) -> None:
        if self.last_chainlink_tick_ts is not None and tick.timestamp_ms >= self.last_chainlink_tick_ts:
            self.chainlink_tick_intervals_seconds.append((tick.timestamp_ms - self.last_chainlink_tick_ts) / 1000.0)
        self.first_chainlink_tick_ts = tick.timestamp_ms if self.first_chainlink_tick_ts is None else min(self.first_chainlink_tick_ts, tick.timestamp_ms)
        self.last_chainlink_tick_ts = tick.timestamp_ms if self.last_chainlink_tick_ts is None else max(self.last_chainlink_tick_ts, tick.timestamp_ms)

    def to_summary(self) -> dict[str, Any]:
        return {
            "chainlink_ticks_received": self.chainlink_ticks_received,
            "chainlink_ticks_parsed": self.chainlink_ticks_parsed,
            "chainlink_parse_errors": self.chainlink_parse_errors,
            "first_chainlink_tick_ts": self.first_chainlink_tick_ts,
            "last_chainlink_tick_ts": self.last_chainlink_tick_ts,
            "avg_chainlink_tick_interval_seconds": statistics.mean(self.chainlink_tick_intervals_seconds) if self.chainlink_tick_intervals_seconds else None,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RTDSLatestPrices:
    chainlink_btc_usd: PriceTick | None = None
    binance_btcusdt: PriceTick | None = None
    warnings: list[str] = field(default_factory=list)

    def update(self, tick: PriceTick, *, now_ms: int | None = None, stale_after_ms: int = 10_000) -> None:
        now = int(now_ms if now_ms is not None else time.time() * 1000)
        previous = self.chainlink_btc_usd if tick.source == "chainlink" else self.binance_btcusdt if tick.source == "binance" else None
        if tick.value <= 0:
            self.warnings.append(f"{tick.source}:{tick.symbol} non-positive price {tick.value}")
        if previous is not None and tick.timestamp_ms < previous.timestamp_ms:
            self.warnings.append(f"{tick.source}:{tick.symbol} non-monotonic timestamp {tick.timestamp_ms} < {previous.timestamp_ms}")
        if now - tick.timestamp_ms > stale_after_ms:
            self.warnings.append(f"{tick.source}:{tick.symbol} stale by {now - tick.timestamp_ms}ms")
        if tick.source == "chainlink" and tick.symbol == "btc/usd":
            self.chainlink_btc_usd = tick
        elif tick.source == "binance" and tick.symbol == "btcusdt":
            self.binance_btcusdt = tick


class RTDSCollector:
    def __init__(self, url: str = RTDS_URL, *, message_timeout: float = 10.0, sample_path: str | Path | None = None, sample_limit: int = 2_000) -> None:
        self.url = url
        self.message_timeout = float(message_timeout)
        self.latest = RTDSLatestPrices()
        self.warnings: list[str] = []
        self.stats = RTDSStats()
        self.sample_path = Path(sample_path) if sample_path is not None else None
        self.sample_limit = int(sample_limit)
        self._samples_written = 0
        if self.sample_path is not None:
            self.sample_path.parent.mkdir(parents=True, exist_ok=True)
            self.sample_path.touch(exist_ok=True)

    async def ticks(self, *, max_duration_seconds: float) -> AsyncIterator[PriceTick]:
        deadline = time.monotonic() + max(0.0, float(max_duration_seconds))
        client = PolymarketMarketWS(self.url, message_timeout=self.message_timeout, max_reconnects=0)
        sock = None
        try:
            sock = await asyncio.to_thread(client._connect)  # public socket, no auth
            await asyncio.to_thread(client._send_json, sock, btc_rtds_subscription_payload())
            last_ping = 0.0
            while time.monotonic() < deadline:
                if time.monotonic() - last_ping >= 5.0:
                    await asyncio.to_thread(client._send_text, sock, "PING")
                    last_ping = time.monotonic()
                try:
                    text = await asyncio.wait_for(asyncio.to_thread(client._recv_text, sock), timeout=min(self.message_timeout, max(0.1, deadline - time.monotonic())))
                except (TimeoutError, asyncio.TimeoutError):
                    continue
                if not text or text == "PONG":
                    continue
                recv_ms = int(time.time() * 1000)
                try:
                    message = json.loads(text)
                except json.JSONDecodeError as exc:
                    self.warnings.append(f"unparsed RTDS text: {text[:80]!r}")
                    self._write_sample({"recv_ts_ms": recv_ms, "parse_status": "json_error", "parse_error": str(exc), "raw_text": text[:1000]})
                    continue
                for item in _message_items(message):
                    ticks = parse_price_ticks_from_message(item, received_ms=recv_ms)
                    is_chainlink_raw = _looks_like_chainlink_btc_message(item)
                    chainlink_ticks = [tick for tick in ticks if tick.source == "chainlink" and tick.symbol == "btc/usd"]
                    if is_chainlink_raw:
                        self.stats.chainlink_ticks_received += 1
                        if chainlink_ticks:
                            self.stats.chainlink_ticks_parsed += len(chainlink_ticks)
                            self._write_sample({"recv_ts_ms": recv_ms, "parse_status": "parsed", "parsed_ticks": [tick.to_dict() for tick in chainlink_ticks], "raw": item})
                        else:
                            self.stats.chainlink_parse_errors += 1
                            self._write_sample({"recv_ts_ms": recv_ms, "parse_status": "parse_error", "parse_error": "chainlink btc message produced no parsed PriceTick", "raw": item})
                    for tick in ticks:
                        self.latest.update(tick, now_ms=recv_ms)
                        if tick.source == "chainlink" and tick.symbol == "btc/usd":
                            self.stats.record_chainlink_tick(tick)
                        yield tick
        except Exception as exc:
            self.warnings.append(f"RTDS unavailable: {type(exc).__name__}: {exc}")
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def _write_sample(self, row: dict[str, Any]) -> None:
        if self.sample_path is None or self._samples_written >= self.sample_limit:
            return
        with self.sample_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")
        self._samples_written += 1


# Backwards-compatible single-tick helper used by price_to_beat.py tests.
def price_tick_from_message(message: dict[str, Any]) -> PriceTick | None:
    ticks = parse_price_ticks_from_message(message)
    return ticks[0] if ticks else None


def parse_price_ticks_from_message(message: Any, *, received_ms: int | None = None) -> list[PriceTick]:
    ticks: list[PriceTick] = []
    for item in _message_items(message):
        if not isinstance(item, dict):
            continue
        topic = str(item.get("topic") or item.get("channel") or "").strip().lower()
        msg_ts = _normalize_timestamp_ms(_first_present(item, ("timestamp", "ts", "time", "received_at", "receivedAt")))
        for payload in _payload_items(item):
            symbol = _normalize_symbol(str(_first_present(payload, ("symbol", "pair", "asset", "ticker")) or _first_present(item, ("symbol", "pair", "asset", "ticker")) or ""))
            value_raw = _first_present(payload, ("value", "price", "p", "answer", "rate", "full_accuracy_value"))
            source_ts = _normalize_timestamp_ms(_first_present(payload, ("timestamp", "ts", "time", "source_ts", "sourceTimestamp", "updated_at", "updatedAt", "publish_time", "publishTime"))) or msg_ts
            if value_raw is None or source_ts is None or not symbol:
                continue
            try:
                value = float(value_raw)
            except (TypeError, ValueError):
                continue
            source = _source_from_topic_symbol(topic, symbol)
            if source not in {"chainlink", "binance"}:
                continue
            warnings = ["non-positive price"] if value <= 0 else []
            ticks.append(PriceTick(source=source, symbol=symbol, timestamp_ms=source_ts, value=value, received_ms=received_ms if received_ms is not None else _normalize_timestamp_ms(_first_present(item, ("received_at", "receivedAt"))) or int(time.time() * 1000), warnings=warnings))
    return ticks


def _message_items(message: Any) -> list[Any]:
    if isinstance(message, list):
        return list(message)
    return [message]


def _payload_items(message: dict[str, Any]) -> list[dict[str, Any]]:
    payload = message.get("payload") if isinstance(message.get("payload"), (dict, list)) else message
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            inherited = {k: v for k, v in payload.items() if k != "data"}
            return [{**inherited, **item} for item in data if isinstance(item, dict)]
        return [payload]
    return []


def _looks_like_chainlink_btc_message(message: Any) -> bool:
    if not isinstance(message, dict):
        return False
    topic = str(message.get("topic") or message.get("channel") or "").lower()
    if topic != "crypto_prices_chainlink":
        return False
    payloads = _payload_items(message)
    if not payloads:
        return True
    return any(_normalize_symbol(str(_first_present(payload, ("symbol", "pair", "asset", "ticker")) or "")) == "btc/usd" for payload in payloads)


def _source_from_topic_symbol(topic: str, symbol: str) -> str:
    if topic == "crypto_prices_chainlink" or "/" in symbol:
        return "chainlink"
    if topic == "crypto_prices" or symbol.endswith("usdt"):
        return "binance"
    return topic


def _normalize_symbol(symbol: str) -> str:
    clean = symbol.strip().lower().replace("-", "/")
    if clean in {"btcusd", "btc_usd"}:
        return "btc/usd"
    if clean == "btc/usdt":
        return "btcusdt"
    return clean.replace("_", "/") if "/" in clean or "_" in clean else clean


def _first_present(mapping: dict[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _normalize_timestamp_ms(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        ts = float(value)
    except (TypeError, ValueError):
        return None
    # Tiny synthetic test timestamps are already treated as milliseconds.
    if 1_000_000_000 <= ts < 100_000_000_000:
        ts *= 1000.0
    elif ts >= 10_000_000_000_000_000:
        ts /= 1000.0
    return int(ts)
