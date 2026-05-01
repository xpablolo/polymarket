"""Read-only Polymarket Gamma API client and market discovery helpers.

Public Gamma endpoints only. This module intentionally contains no auth, no
wallet, no signing, and no trading-capable operations.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class PolymarketGammaError(RuntimeError):
    """Raised when public Gamma market-data retrieval fails."""


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    backoff_seconds: float = 1.0


class PolymarketGammaClient:
    """Small dependency-light client for public Gamma market/event data."""

    def __init__(
        self,
        base_url: str = "https://gamma-api.polymarket.com",
        *,
        timeout: float = 20.0,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retry_policy = retry_policy or RetryPolicy()

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode(_clean_params(params or {}), doseq=True)}" if params else ""
        url = f"{self.base_url}{path}{query}"
        last_error: Exception | None = None
        attempts = max(1, self.retry_policy.max_retries + 1)
        for attempt in range(attempts):
            request = Request(url, headers={"User-Agent": "pm-sports-research/0.1"}, method="GET")
            try:
                with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public read-only endpoint
                    payload = response.read().decode("utf-8")
                    return json.loads(payload) if payload else None
            except HTTPError as exc:
                last_error = exc
                if exc.code not in {408, 409, 425, 429, 500, 502, 503, 504} or attempt == attempts - 1:
                    raise PolymarketGammaError(f"Gamma GET {path} failed with HTTP {exc.code}: {exc.reason}") from exc
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt == attempts - 1:
                    raise PolymarketGammaError(f"Gamma GET {path} failed after {attempts} attempts: {exc}") from exc
            time.sleep(self.retry_policy.backoff_seconds * (2**attempt))
        raise PolymarketGammaError(f"Gamma GET {path} failed: {last_error}")

    def list_events(self, **params: Any) -> list[dict[str, Any]]:
        payload = self.get_json("/events", params=params)
        return _as_list(payload)

    def list_markets(self, **params: Any) -> list[dict[str, Any]]:
        payload = self.get_json("/markets", params=params)
        return _as_list(payload)

    def list_tags(self) -> list[dict[str, Any]]:
        return _as_list(self.get_json("/tags"))

    def list_sports(self) -> list[dict[str, Any]]:
        return _as_list(self.get_json("/sports"))

    def iter_active_events(self, *, limit: int = 100, max_records: int = 500) -> list[dict[str, Any]]:
        """Fetch active, open events with offset pagination."""
        collected: list[dict[str, Any]] = []
        page_size = max(1, min(limit, 100))
        offset = 0
        while len(collected) < max_records:
            page = self.list_events(active="true", closed="false", limit=page_size, offset=offset)
            if not page:
                break
            collected.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return collected[:max_records]

    def iter_active_markets(self, *, limit: int = 100, max_records: int = 500) -> list[dict[str, Any]]:
        """Fallback active markets pagination for cases where event flattening is sparse."""
        collected: list[dict[str, Any]] = []
        page_size = max(1, min(limit, 100))
        offset = 0
        while len(collected) < max_records:
            page = self.list_markets(active="true", closed="false", limit=page_size, offset=offset)
            if not page:
                break
            collected.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return collected[:max_records]


# Backwards-compatible alias used by older imports.
GammaClient = PolymarketGammaClient


def _clean_params(params: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in params.items() if value is not None}


def _as_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "events", "markets", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


__all__ = ["GammaClient", "PolymarketGammaClient", "PolymarketGammaError", "RetryPolicy"]
