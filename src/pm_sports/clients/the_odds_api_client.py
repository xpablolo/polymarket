"""Read-only The Odds API client and normalizer.

Uses The Odds API v4 public market-data endpoints:
- GET /v4/sports/
- GET /v4/sports/{sport}/odds/

No API keys are hardcoded. In non-mock mode the key must come from the
THE_ODDS_API_KEY environment variable or an explicit constructor parameter.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pm_sports.clients.odds_provider_base import MissingOddsAPIKeyError, OddsProviderBase, OddsProviderError
from pm_sports.data.football_market_parsing import external_subtype_for_provider_market


THE_ODDS_API_BASE_URL = "https://api.the-odds-api.com"
THE_ODDS_API_SOURCE = "the_odds_api"
SAFE_RESPONSE_HEADER_NAMES = {
    "x-requests-remaining",
    "x-requests-used",
    "x-requests-last",
    "x-requests-reset",
    "x-ratelimit-remaining",
    "x-ratelimit-used",
    "x-ratelimit-limit",
    "x-ratelimit-reset",
    "ratelimit-remaining",
    "ratelimit-limit",
    "ratelimit-reset",
}
FOOTBALL_ODDS_COLUMNS = [
    "timestamp",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "market_type",
    "bookmaker",
    "outcome",
    "decimal_odds",
    "line",
    "handicap",
    "source",
    "provider",
    "provider_event_id",
    "bookmaker_key",
    "provider_market_key",
    "external_market_subtype",
    "external_period",
    "external_supported_for_pm_matching",
    "notes",
    "event_id_external",
    "is_live",
    "period",
    "raw_json",
    "external_group_id",
    "normalized_event_name",
    "group_bookmaker",
    "group_market_type",
    "group_line",
    "group_valid",
    "group_warning",
    "devig_prob_by_bookmaker",
    "bookmaker_overround",
    "bookmaker_selected",
    "selection_reason",
]


@dataclass(frozen=True)
class OddsProviderRetryPolicy:
    max_retries: int = 3
    backoff_seconds: float = 1.0


@dataclass
class OddsNormalizationResult:
    rows: list[dict[str, Any]]
    warnings: list[dict[str, Any]] = field(default_factory=list)


class TheOddsAPIClient(OddsProviderBase):
    """Dependency-light The Odds API v4 read-only client."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = THE_ODDS_API_BASE_URL,
        timeout: float = 20.0,
        retry_policy: OddsProviderRetryPolicy | None = None,
        mock: bool = False,
        mock_fixture_path: str | Path | None = None,
    ) -> None:
        self.mock = bool(mock)
        self.api_key = api_key or os.getenv("THE_ODDS_API_KEY")
        if not self.mock and not self.api_key:
            raise MissingOddsAPIKeyError("THE_ODDS_API_KEY is required unless --mock is used; no key is hardcoded or read from .env")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retry_policy = retry_policy or OddsProviderRetryPolicy()
        self.mock_fixture_path = Path(mock_fixture_path) if mock_fixture_path else Path("data/examples/the_odds_api_football_mock.json")
        self.last_response_headers: dict[str, str] = {}
        self.last_response_status_code: int | None = None
        self.last_response_headers_safe: dict[str, str] = {}

    def fetch_odds(self, **kwargs: Any) -> Any:
        return self.get_odds(**kwargs)

    def get_sports(self) -> list[dict[str, Any]]:
        if self.mock:
            self.last_response_status_code = 200
            self.last_response_headers_safe = {}
            return [{"key": "soccer_epl", "group": "Soccer", "title": "EPL", "description": "English Premier League", "active": True, "has_outrights": False}]
        return self._get_json("/v4/sports/", params={"apiKey": self.api_key})

    def get_odds(
        self,
        sport_key: str,
        regions: str,
        markets: str,
        odds_format: str = "decimal",
        bookmakers: str | None = None,
    ) -> list[dict[str, Any]]:
        if self.mock:
            self.last_response_status_code = 200
            self.last_response_headers_safe = {}
            return load_mock_odds_fixture(self.mock_fixture_path)
        params = {
            "apiKey": self.api_key,
            "regions": regions,
            "markets": markets,
            "oddsFormat": odds_format,
            "dateFormat": "iso",
        }
        if bookmakers:
            params["bookmakers"] = bookmakers
        payload = self._get_json(f"/v4/sports/{sport_key}/odds/", params=params)
        return payload if isinstance(payload, list) else []

    def normalize_odds(self, raw: Any) -> list[dict[str, Any]]:
        return normalize_the_odds_api_odds(raw).rows

    def normalize_odds_with_warnings(self, raw: Any) -> OddsNormalizationResult:
        return normalize_the_odds_api_odds(raw)

    def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        query = f"?{urlencode(params, doseq=True)}"
        url = f"{self.base_url}{path}{query}"
        attempts = max(1, int(self.retry_policy.max_retries) + 1)
        last_error: Exception | None = None
        for attempt in range(attempts):
            request = Request(url, headers={"User-Agent": "pm-sports-research/0.1"}, method="GET")
            try:
                with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - read-only market-data endpoint
                    self.last_response_headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
                    self.last_response_status_code = int(getattr(response, "status", 200) or 200)
                    self.last_response_headers_safe = safe_response_headers(self.last_response_headers)
                    payload = response.read().decode("utf-8")
                    return json.loads(payload) if payload else {}
            except HTTPError as exc:
                last_error = exc
                retryable = exc.code in {408, 409, 425, 429, 500, 502, 503, 504}
                if not retryable or attempt == attempts - 1:
                    raise OddsProviderError(f"The Odds API GET {path} failed with HTTP {exc.code}: {exc.reason}") from exc
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt == attempts - 1:
                    raise OddsProviderError(f"The Odds API GET {path} failed after {attempts} attempts: {exc}") from exc
            time.sleep(float(self.retry_policy.backoff_seconds) * (2**attempt))
        raise OddsProviderError(f"The Odds API GET {path} failed: {last_error}")


def load_mock_odds_fixture(path: str | Path) -> list[dict[str, Any]]:
    fixture = Path(path)
    if not fixture.exists():
        raise FileNotFoundError(f"The Odds API mock fixture not found: {fixture}")
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and isinstance(payload.get("events"), list):
        return payload["events"]
    return payload if isinstance(payload, list) else []


def safe_response_headers(headers: dict[str, str]) -> dict[str, str]:
    """Keep only rate-limit/quota headers. Never include auth or request URLs."""
    return {key: value for key, value in headers.items() if key.lower() in SAFE_RESPONSE_HEADER_NAMES}


def normalize_the_odds_api_odds(raw: Any) -> OddsNormalizationResult:
    events = raw if isinstance(raw, list) else []
    rows: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    normalized_at = datetime.now(timezone.utc).isoformat()
    for event in events:
        if not isinstance(event, dict):
            warnings.append({"code": "INVALID_EVENT", "message": "event is not an object"})
            continue
        home_team = str(event.get("home_team") or "").strip()
        away_team = str(event.get("away_team") or "").strip()
        event_name = f"{home_team} vs {away_team}".strip(" vs") or str(event.get("id") or "")
        sport_key = str(event.get("sport_key") or "")
        league = str(event.get("sport_title") or sport_key)
        for bookmaker in event.get("bookmakers") or []:
            if not isinstance(bookmaker, dict):
                warnings.append({"code": "INVALID_BOOKMAKER", "event_id": event.get("id"), "message": "bookmaker is not an object"})
                continue
            bookmaker_name = str(bookmaker.get("title") or bookmaker.get("key") or "").strip()
            bookmaker_key = str(bookmaker.get("key") or "").strip()
            bookmaker_update = str(bookmaker.get("last_update") or normalized_at)
            for market in bookmaker.get("markets") or []:
                if not isinstance(market, dict):
                    warnings.append({"code": "INVALID_MARKET", "event_id": event.get("id"), "bookmaker": bookmaker_key, "message": "market is not an object"})
                    continue
                market_key = str(market.get("key") or "").strip()
                market_type = map_the_odds_api_market_type(market_key)
                if not market_type:
                    warnings.append({"code": "UNSUPPORTED_MARKET", "event_id": event.get("id"), "bookmaker": bookmaker_key, "market": market_key})
                    continue
                market_update = str(market.get("last_update") or bookmaker_update)
                for outcome in market.get("outcomes") or []:
                    row = _normalize_outcome(
                        event=event,
                        bookmaker_name=bookmaker_name,
                        bookmaker_key=bookmaker_key,
                        market=market,
                        market_type=market_type,
                        outcome=outcome,
                        event_name=event_name,
                        home_team=home_team,
                        away_team=away_team,
                        league=league,
                        timestamp=market_update,
                    )
                    if row is None:
                        warnings.append(
                            {
                                "code": "INVALID_ODDS_SKIPPED",
                                "event_id": event.get("id"),
                                "bookmaker": bookmaker_key,
                                "market": market_key,
                                "outcome": (outcome or {}).get("name") if isinstance(outcome, dict) else "",
                                "message": "missing/invalid outcome name or decimal price <= 1",
                            }
                        )
                        continue
                    rows.append(row)
    return OddsNormalizationResult(rows=rows, warnings=warnings)


def map_the_odds_api_market_type(market_key: str) -> str:
    return {"h2h": "match_winner", "totals": "over_under"}.get(str(market_key or "").strip().lower(), "")


def _normalize_outcome(
    *,
    event: dict[str, Any],
    bookmaker_name: str,
    bookmaker_key: str,
    market: dict[str, Any],
    market_type: str,
    outcome: Any,
    event_name: str,
    home_team: str,
    away_team: str,
    league: str,
    timestamp: str,
) -> dict[str, Any] | None:
    if not isinstance(outcome, dict):
        return None
    outcome_name = str(outcome.get("name") or "").strip()
    price = _float_or_none(outcome.get("price"))
    if not outcome_name or price is None or price <= 1.0:
        return None
    line = ""
    if market_type == "over_under":
        point = _float_or_none(outcome.get("point"))
        if point is None:
            return None
        line = _format_line(point)
    subtype = external_subtype_for_provider_market(str(market.get("key") or ""), market_type)
    raw_ref = {
        "event_id": event.get("id"),
        "bookmaker": bookmaker_key,
        "market": market.get("key"),
        "outcome": outcome,
    }
    return {
        "timestamp": timestamp,
        "event_name": event_name,
        "home_team": home_team,
        "away_team": away_team,
        "start_time": str(event.get("commence_time") or ""),
        "sport": "football",
        "league": league,
        "market_type": market_type,
        "bookmaker": bookmaker_name,
        "outcome": outcome_name,
        "decimal_odds": price,
        "line": line,
        "handicap": "",
        "source": THE_ODDS_API_SOURCE,
        "provider": THE_ODDS_API_SOURCE,
        "provider_event_id": str(event.get("id") or ""),
        "bookmaker_key": bookmaker_key,
        "provider_market_key": str(market.get("key") or ""),
        "external_market_subtype": subtype.market_subtype,
        "external_period": subtype.period,
        "external_supported_for_pm_matching": subtype.is_supported_for_external_fair_value,
        "notes": f"The Odds API v4 {market.get('key')} normalized read-only; bookmaker={bookmaker_key}",
        "event_id_external": str(event.get("id") or ""),
        "is_live": "false",
        "period": "full_time",
        "raw_json": json.dumps(raw_ref, sort_keys=True, default=str),
    }


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _format_line(value: float) -> str:
    return f"{float(value):.1f}" if float(value).is_integer() else f"{float(value):g}"


__all__ = [
    "FOOTBALL_ODDS_COLUMNS",
    "OddsNormalizationResult",
    "OddsProviderRetryPolicy",
    "SAFE_RESPONSE_HEADER_NAMES",
    "THE_ODDS_API_SOURCE",
    "TheOddsAPIClient",
    "load_mock_odds_fixture",
    "map_the_odds_api_market_type",
    "normalize_the_odds_api_odds",
    "safe_response_headers",
]
