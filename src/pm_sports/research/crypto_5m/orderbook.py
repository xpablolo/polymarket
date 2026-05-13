"""Public CLOB orderbook reads and normalization for BTC 5m research."""
from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, MarketSnapshot, NormalizedOrderBook, OrderBookLevel

CLOB_BASE_URL = "https://clob.polymarket.com"
LOGGER = logging.getLogger(__name__)


class OrderBookError(RuntimeError):
    pass


class ClobOrderBookClient:
    def __init__(self, base_url: str = CLOB_BASE_URL, *, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)

    def get_orderbook(self, token_id: str) -> dict[str, Any]:
        clean_token = str(token_id).strip()
        if not clean_token:
            raise OrderBookError("token_id is required")
        url = f"{self.base_url}/book?{urlencode({'token_id': clean_token})}"
        request = Request(url, headers={"User-Agent": "pm-sports-research/0.1"}, method="GET")
        try:
            with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public CLOB GET only
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise OrderBookError(f"CLOB GET /book failed HTTP {exc.code}: {body}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise OrderBookError(f"CLOB GET /book failed: {exc}") from exc


def get_orderbook(token_id: str, *, client: Any | None = None) -> NormalizedOrderBook:
    book_client = client or ClobOrderBookClient()
    return normalize_orderbook(book_client.get_orderbook(token_id), expected_token_id=token_id)


def normalize_orderbook(payload: dict[str, Any] | None, *, expected_token_id: str = "") -> NormalizedOrderBook:
    raw = dict(payload or {})
    token_id = str(raw.get("asset_id") or raw.get("assetId") or raw.get("token_id") or raw.get("tokenId") or expected_token_id or "").strip()
    warnings: list[str] = []
    if expected_token_id and token_id and str(expected_token_id) != token_id:
        raise OrderBookError(f"Orderbook token_id mismatch: expected {expected_token_id}, got {token_id}")
    if expected_token_id and not token_id:
        token_id = str(expected_token_id)
    bids = _levels(raw.get("bids"), side="bids", warnings=warnings)
    asks = _levels(raw.get("asks"), side="asks", warnings=warnings)
    bids.sort(key=lambda level: level.price, reverse=True)
    asks.sort(key=lambda level: level.price)
    best_bid = bids[0].price if bids else None
    best_ask = asks[0].price if asks else None
    top_bid_size = bids[0].size if bids else None
    top_ask_size = asks[0].size if asks else None
    mid = (best_bid + best_ask) / 2.0 if best_bid is not None and best_ask is not None else None
    spread = best_ask - best_bid if best_bid is not None and best_ask is not None else None
    if best_bid is None or best_ask is None:
        warnings.append("empty or one-sided book")
    if best_bid is not None and not 0.0 <= best_bid <= 1.0:
        raise OrderBookError(f"best_bid out of [0,1]: {best_bid}")
    if best_ask is not None and not 0.0 <= best_ask <= 1.0:
        raise OrderBookError(f"best_ask out of [0,1]: {best_ask}")
    if best_bid is not None and best_ask is not None and best_bid > best_ask:
        raise OrderBookError(f"crossed normalized book: best_bid={best_bid} > best_ask={best_ask}")
    return NormalizedOrderBook(
        token_id=token_id,
        condition_id=str(raw.get("market") or raw.get("condition_id") or raw.get("conditionId") or ""),
        timestamp=str(raw.get("timestamp") or ""),
        best_bid=best_bid,
        best_ask=best_ask,
        mid=mid,
        spread=spread,
        top_bid_size=top_bid_size,
        top_ask_size=top_ask_size,
        bids=bids,
        asks=asks,
        raw=raw,
        warnings=warnings,
    )


def fetch_market_snapshot(window: BTC5MMarketWindow, *, client: Any | None = None, ts_ms: int | None = None) -> MarketSnapshot:
    book_client = client or ClobOrderBookClient()
    up = get_orderbook(window.up_token_id, client=book_client)
    down = get_orderbook(window.down_token_id, client=book_client)
    warnings = list(window.warnings) + [f"up_book:{w}" for w in up.warnings] + [f"down_book:{w}" for w in down.warnings]
    synthetic_mid_sum = None
    synthetic_spread_sum = None
    if up.mid is not None and down.mid is not None:
        synthetic_mid_sum = up.mid + down.mid
        if not 0.85 <= synthetic_mid_sum <= 1.15:
            warnings.append(f"synthetic up_mid+down_mid={synthetic_mid_sum:.4f} outside [0.85,1.15]")
    if up.spread is not None and down.spread is not None:
        synthetic_spread_sum = up.spread + down.spread
    for warning in warnings:
        LOGGER.warning("BTC5M snapshot warning for %s: %s", window.market_slug, warning)
    return MarketSnapshot(
        event_slug=window.event_slug,
        market_slug=window.market_slug,
        condition_id=window.condition_id,
        ts_ms=ts_ms if ts_ms is not None else int(time.time() * 1000),
        up=up,
        down=down,
        synthetic_mid_sum=synthetic_mid_sum,
        synthetic_spread_sum=synthetic_spread_sum,
        warnings=warnings,
    )


def _levels(value: Any, *, side: str, warnings: list[str]) -> list[OrderBookLevel]:
    if not value:
        return []
    if not isinstance(value, list):
        warnings.append(f"{side} is not a list")
        return []
    levels: list[OrderBookLevel] = []
    for item in value:
        try:
            if isinstance(item, dict):
                price = float(item.get("price"))
                size = float(item.get("size"))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                price = float(item[0])
                size = float(item[1])
            else:
                warnings.append(f"skipped malformed {side} level")
                continue
        except (TypeError, ValueError):
            warnings.append(f"skipped non-numeric {side} level")
            continue
        if not 0.0 <= price <= 1.0:
            raise OrderBookError(f"{side} level price out of [0,1]: {price}")
        if size < 0:
            warnings.append(f"skipped negative-size {side} level")
            continue
        levels.append(OrderBookLevel(price=price, size=size))
    return levels
