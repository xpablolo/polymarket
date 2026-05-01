"""Read-only Polymarket Gamma API client."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pm_sports.schemas import Market


class GammaClient:
    """Tiny public Gamma client for markets, events, and sports metadata."""

    def __init__(self, base_url: str = "https://gamma-api.polymarket.com", timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode(params or {}, doseq=True)}" if params else ""
        request = Request(f"{self.base_url}{path}{query}", headers={"User-Agent": "pm-sports-research/0.1"})
        with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public docs endpoint
            return json.loads(response.read().decode("utf-8"))

    def list_markets(self, **params: Any) -> list[dict[str, Any]]:
        return self._get("/markets", params=params)

    def list_events(self, **params: Any) -> list[dict[str, Any]]:
        return self._get("/events", params=params)

    def list_sports(self) -> list[dict[str, Any]]:
        return self._get("/sports")

    @staticmethod
    def parse_market(raw: dict[str, Any]) -> Market:
        token_ids: list[str] = []
        for key in ("clobTokenIds", "tokenIds"):
            value = raw.get(key)
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                    token_ids.extend(str(item) for item in parsed)
                except json.JSONDecodeError:
                    token_ids.append(value)
            elif isinstance(value, list):
                token_ids.extend(str(item) for item in value)
        outcomes = raw.get("outcomes") or []
        if isinstance(outcomes, str):
            try:
                outcomes = json.loads(outcomes)
            except json.JSONDecodeError:
                outcomes = [outcomes]
        return Market(
            id=str(raw.get("id") or raw.get("conditionId") or raw.get("marketId") or ""),
            question=str(raw.get("question") or raw.get("title") or ""),
            slug=raw.get("slug"),
            event_slug=raw.get("eventSlug"),
            outcomes=[str(item) for item in outcomes],
            token_ids=token_ids,
            active=bool(raw.get("active", True)),
            closed=bool(raw.get("closed", False)),
            enable_order_book=bool(raw.get("enableOrderBook", False)),
            sport=raw.get("sport") or raw.get("sportName"),
            league=raw.get("league") or raw.get("leagueName"),
            raw=raw,
        )
