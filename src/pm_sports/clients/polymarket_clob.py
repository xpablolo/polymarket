"""Read-only Polymarket CLOB market-data client.

Only public GET /book?token_id=... is used by the collection path. No auth
headers, API keys, wallets, signatures, orders, or trading endpoints exist here.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class PolymarketCLOBError(RuntimeError):
    """Raised when public CLOB market-data retrieval fails."""


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    backoff_seconds: float = 1.0


class CLOBReadOnlyClient:
    """Dependency-light public CLOB client with explicit read-only surface."""

    def __init__(
        self,
        base_url: str = "https://clob.polymarket.com",
        *,
        timeout: float = 20.0,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retry_policy = retry_policy or RetryPolicy()

    def get_order_book(self, token_id: str) -> dict[str, Any]:
        """Fetch one public order book. This is read-only and unauthenticated."""
        if not token_id or not str(token_id).strip():
            raise ValueError("token_id is required for public CLOB /book")
        payload = self._get_json("/book", params={"token_id": str(token_id)})
        return payload if isinstance(payload, dict) else {}

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode(params or {}, doseq=True)}" if params else ""
        url = f"{self.base_url}{path}{query}"
        last_error: Exception | None = None
        attempts = max(1, self.retry_policy.max_retries + 1)
        for attempt in range(attempts):
            # Deliberately no Authorization / POLY_* / API key headers.
            request = Request(url, headers={"User-Agent": "pm-sports-research/0.1"}, method="GET")
            try:
                with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public read-only endpoint
                    payload = response.read().decode("utf-8")
                    return json.loads(payload) if payload else {}
            except HTTPError as exc:
                last_error = exc
                if exc.code not in {408, 409, 425, 429, 500, 502, 503, 504} or attempt == attempts - 1:
                    raise PolymarketCLOBError(f"CLOB GET {path} failed with HTTP {exc.code}: {exc.reason}") from exc
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt == attempts - 1:
                    raise PolymarketCLOBError(f"CLOB GET {path} failed after {attempts} attempts: {exc}") from exc
            time.sleep(self.retry_policy.backoff_seconds * (2**attempt))
        raise PolymarketCLOBError(f"CLOB GET {path} failed: {last_error}")


PolymarketCLOBClient = CLOBReadOnlyClient

__all__ = ["CLOBReadOnlyClient", "PolymarketCLOBClient", "PolymarketCLOBError", "RetryPolicy"]
