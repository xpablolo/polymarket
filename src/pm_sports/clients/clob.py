"""Deprecated compatibility CLOB helpers.

DEPRECATED: the official Phase 2+ read-only collection path uses
``pm_sports.clients.polymarket_clob.CLOBReadOnlyClient`` and only calls public
``GET /book?token_id=...`` through ``src/pm_sports/clients/polymarket_clob.py``.

This module is kept only for legacy imports. Do not route CLI collectors or new
research-data code through it. It still contains no authentication, signing,
private keys, wallets, or order-placement endpoints.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pm_sports.schemas import OrderBookSnapshot, PriceLevel


class CLOBReadOnlyClient:
    """Deprecated legacy client; prefer ``clients.polymarket_clob.CLOBReadOnlyClient``."""
    def __init__(self, base_url: str = "https://clob.polymarket.com", timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, path: str, params: dict[str, Any] | None = None, body: Any | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode("utf-8")
        query = f"?{urlencode(params or {}, doseq=True)}" if params else ""
        request = Request(
            f"{self.base_url}{path}{query}",
            data=data,
            headers={"User-Agent": "pm-sports-research/0.1", "Content-Type": "application/json"},
            method="POST" if body is not None else "GET",
        )
        with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public data endpoint
            return json.loads(response.read().decode("utf-8"))

    def get_order_book(self, token_id: str) -> dict[str, Any]:
        return self._request("/book", params={"token_id": token_id})

    def get_books(self, token_ids: list[str]) -> Any:
        return self._request("/books", body=[{"token_id": token_id} for token_id in token_ids])

    def get_prices(self, token_ids: list[str], side: str = "BUY") -> Any:
        return self._request("/prices", body=[{"token_id": token_id, "side": side} for token_id in token_ids])

    def get_midpoints(self, token_ids: list[str]) -> Any:
        return self._request("/midpoints", body=[{"token_id": token_id} for token_id in token_ids])

    def get_spreads(self, token_ids: list[str]) -> Any:
        return self._request("/spreads", body=[{"token_id": token_id} for token_id in token_ids])

    @staticmethod
    def parse_order_book(raw: dict[str, Any], *, market_id: str = "") -> OrderBookSnapshot:
        def levels(values: list[dict[str, Any]]) -> list[PriceLevel]:
            return [PriceLevel(price=float(item["price"]), size=float(item["size"])) for item in values]

        token_id = str(raw.get("asset_id") or raw.get("token_id") or raw.get("tokenId") or "")
        return OrderBookSnapshot(
            market_id=market_id or str(raw.get("market") or raw.get("market_id") or ""),
            token_id=token_id,
            bids=levels(raw.get("bids") or []),
            asks=levels(raw.get("asks") or []),
            tick_size=float(raw["tick_size"]) if raw.get("tick_size") is not None else None,
            min_order_size=float(raw["min_order_size"]) if raw.get("min_order_size") is not None else None,
            raw=raw,
        )
