"""Discovery for BTC 5-minute Up/Down Polymarket windows."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow

GAMMA_BASE_URL = "https://gamma-api.polymarket.com"
PUBLIC_POLYMARKET_EVENT_URL = "https://polymarket.com/event/{slug}"
LOGGER = logging.getLogger(__name__)


class DiscoveryError(RuntimeError):
    """Raised when a BTC 5m market cannot be discovered or normalized safely."""


def deterministic_btc_5m_slug(now_utc: datetime | int | float | None = None) -> str:
    ts = _unix_seconds(now_utc)
    return f"btc-updown-5m-{(ts // 300) * 300}"


def candidate_btc_5m_slugs(now_utc: datetime | int | float | None = None) -> list[str]:
    ts = (_unix_seconds(now_utc) // 300) * 300
    return [f"btc-updown-5m-{candidate}" for candidate in (ts, ts - 300, ts + 300)]


class GammaClient:
    def __init__(self, base_url: str = GAMMA_BASE_URL, *, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)

    def get_event_by_slug(self, slug: str) -> Any:
        return self._get_json(f"/events/slug/{slug}")

    def get_market_by_slug(self, slug: str) -> Any:
        return self._get_json(f"/markets/slug/{slug}")

    def list_active_events(self, *, limit: int = 200) -> Any:
        return self._get_json("/events", {"active": "true", "closed": "false", "limit": int(limit)})

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode({k: v for k, v in (params or {}).items() if v is not None})}" if params else ""
        url = f"{self.base_url}{path}{query}"
        request = Request(url, headers={"User-Agent": "pm-sports-research/0.1"}, method="GET")
        try:
            with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public Gamma GET only
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code == 404:
                return None
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise DiscoveryError(f"Gamma GET {path} failed HTTP {exc.code}: {body}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise DiscoveryError(f"Gamma GET {path} failed: {exc}") from exc


def discover_btc_5m_window(now_utc: datetime | int | float | None = None, *, gamma_client: Any | None = None, fallback_active_events: bool = True) -> BTC5MMarketWindow:
    client = gamma_client or GammaClient()
    errors: list[str] = []
    for slug in candidate_btc_5m_slugs(now_utc):
        for source_type, getter in (("event_slug", client.get_event_by_slug), ("market_slug", client.get_market_by_slug)):
            try:
                payload = getter(slug)
            except Exception as exc:
                errors.append(f"{source_type}:{slug}: {exc}")
                continue
            for event, market in _event_market_pairs(payload, slug=slug):
                if _looks_like_btc_5m(event, market, slug):
                    return normalize_btc_5m_window(event=event, market=market, source_type=source_type, selected_slug=slug)
    if fallback_active_events:
        try:
            events = _as_list(client.list_active_events(limit=200))
        except Exception as exc:
            errors.append(f"fallback_active_events: {exc}")
            events = []
        candidates: list[BTC5MMarketWindow] = []
        for event in events:
            if not isinstance(event, dict):
                continue
            for _, market in _event_market_pairs(event, slug=""):
                if _looks_like_btc_5m(event, market, ""):
                    try:
                        candidates.append(normalize_btc_5m_window(event=event, market=market, source_type="fallback_active_events", selected_slug=str(event.get("slug") or market.get("slug") or "")))
                    except DiscoveryError as exc:
                        errors.append(str(exc))
        if candidates:
            target_ts = (_unix_seconds(now_utc) // 300) * 300
            return sorted(candidates, key=lambda w: (abs((w.start_ts or target_ts) - target_ts), (w.start_ts or target_ts) < target_ts))[0]
    raise DiscoveryError("Could not discover BTC 5m Up/Down market. " + ("; ".join(errors[-5:]) if errors else "No matching Gamma payloads."))


def normalize_btc_5m_window(*, event: dict[str, Any], market: dict[str, Any], source_type: str, selected_slug: str = "") -> BTC5MMarketWindow:
    warnings: list[str] = []
    event_slug = _clean_str(event.get("slug") or selected_slug or market.get("eventSlug") or market.get("event_slug"))
    market_slug = _clean_str(market.get("slug") or selected_slug or event_slug)
    condition_id = _clean_str(_first(market, "conditionId", "condition_id", "conditionID", "market", "id"))
    if not condition_id:
        raise DiscoveryError(f"Missing conditionId for BTC 5m market slug={market_slug or event_slug}")
    outcomes = _parse_jsonish_list(_first(market, "outcomes", "tokens", "outcomeNames"), field_name="outcomes")
    token_ids = _parse_jsonish_list(_first(market, "clobTokenIds", "clob_token_ids", "clobTokenIDs"), field_name="clobTokenIds")
    up_token_id, down_token_id = _map_up_down_tokens(outcomes, token_ids, market_slug)
    start_ts, parsed_start = _parse_window_ts(_first(market, "startDate", "startDateIso", "startTime", "windowStart", "start_ts"))
    end_ts, parsed_end = _parse_window_ts(_first(market, "endDate", "endDateIso", "endTime", "windowEnd", "end_ts"))
    slug_start = _slug_start_ts(market_slug or event_slug or selected_slug)
    if start_ts is None and slug_start is not None:
        start_ts = slug_start
        warnings.append("missing parsed start time; inferred start_ts from slug")
    elif not parsed_start:
        warnings.append("missing parsed start time")
    if end_ts is None and start_ts is not None:
        end_ts = start_ts + 300
        warnings.append("missing parsed end time; inferred end_ts as start_ts+300")
    elif not parsed_end:
        warnings.append("missing parsed end time")
    if start_ts is not None and end_ts is not None:
        duration = end_ts - start_ts
        if abs(duration - 300) > 10:
            warnings.append(f"window duration is {duration}s, expected approximately 300s")
            if slug_start is not None:
                start_ts = slug_start
                end_ts = slug_start + 300
                warnings.append("using slug-implied 300s window because parsed Gamma duration was not approximately 300s")
    window = BTC5MMarketWindow(
        event_slug=event_slug,
        market_slug=market_slug,
        condition_id=condition_id,
        start_ts=start_ts,
        end_ts=end_ts,
        question=_clean_str(_first(market, "question", "title") or event.get("title")),
        title=_clean_str(event.get("title") or market.get("title") or market.get("question")),
        up_token_id=up_token_id,
        down_token_id=down_token_id,
        raw_outcomes=outcomes,
        raw_clob_token_ids=token_ids,
        active=bool(_first(market, "active") if _first(market, "active") is not None else event.get("active", False)),
        closed=bool(_first(market, "closed") if _first(market, "closed") is not None else event.get("closed", False)),
        source_url=PUBLIC_POLYMARKET_EVENT_URL.format(slug=event_slug or market_slug),
        source_type=source_type,
        warnings=warnings,
    )
    for warning in warnings:
        LOGGER.warning("BTC5M discovery warning for %s: %s", window.market_slug, warning)
    return window


def _event_market_pairs(payload: Any, *, slug: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    rows = _as_list(payload)
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        markets = _as_list(row.get("markets"))
        if markets:
            for market in markets:
                if isinstance(market, dict):
                    pairs.append((row, market))
        elif "conditionId" in row or "clobTokenIds" in row or "outcomes" in row:
            pairs.append(({"slug": row.get("eventSlug") or row.get("event_slug") or slug, "title": row.get("title") or row.get("question")}, row))
    return pairs


def _looks_like_btc_5m(event: dict[str, Any], market: dict[str, Any], selected_slug: str) -> bool:
    haystack = " ".join(_clean_str(x).lower() for x in (selected_slug, event.get("slug"), market.get("slug"), event.get("title"), market.get("question"), market.get("title")))
    return "btc" in haystack and ("5m" in haystack or "5-min" in haystack or "5 minute" in haystack or "5-minute" in haystack or "updown-5m" in haystack) and ("up" in haystack or "down" in haystack)


def _map_up_down_tokens(outcomes: list[Any], token_ids: list[Any], market_slug: str) -> tuple[str, str]:
    if len(outcomes) < 2 or len(token_ids) < 2:
        raise DiscoveryError(f"Missing outcomes/clobTokenIds mapping for BTC 5m market slug={market_slug}: outcomes={outcomes!r} token_ids={token_ids!r}")
    labels = [_outcome_label(outcome).lower() for outcome in outcomes]
    up_index = next((idx for idx, label in enumerate(labels) if label in {"up", "higher", "yes up"}), None)
    down_index = next((idx for idx, label in enumerate(labels) if label in {"down", "lower", "yes down"}), None)
    if up_index is None:
        up_index = next((idx for idx, label in enumerate(labels) if "up" in label), None)
    if down_index is None:
        down_index = next((idx for idx, label in enumerate(labels) if "down" in label), None)
    if up_index is None or down_index is None or up_index >= len(token_ids) or down_index >= len(token_ids):
        raise DiscoveryError(f"Could not map Up/Down outcomes to clobTokenIds for slug={market_slug}: outcomes={outcomes!r} token_ids={token_ids!r}")
    up_token = _clean_str(token_ids[up_index])
    down_token = _clean_str(token_ids[down_index])
    if not up_token or not down_token:
        raise DiscoveryError(f"Blank Up/Down token ID for slug={market_slug}: outcomes={outcomes!r} token_ids={token_ids!r}")
    return up_token, down_token


def _parse_jsonish_list(value: Any, *, field_name: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DiscoveryError(f"Invalid JSON in {field_name}: {value!r}") from exc
        if not isinstance(parsed, list):
            raise DiscoveryError(f"Expected list in {field_name}, got {type(parsed).__name__}")
        return parsed
    raise DiscoveryError(f"Expected list or JSON string for {field_name}, got {type(value).__name__}")


def _parse_window_ts(value: Any) -> tuple[int | None, bool]:
    if value is None or value == "":
        return None, False
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 10_000_000_000:
            ts //= 1000
        return ts, True
    text = str(value).strip()
    if text.isdigit():
        ts = int(text)
        if ts > 10_000_000_000:
            ts //= 1000
        return ts, True
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()), True
    except ValueError:
        return None, False


def _slug_start_ts(slug: str) -> int | None:
    try:
        return int(str(slug).rsplit("-", 1)[-1])
    except (TypeError, ValueError):
        return None


def _unix_seconds(now_utc: datetime | int | float | None) -> int:
    if now_utc is None:
        return int(datetime.now(timezone.utc).timestamp())
    if isinstance(now_utc, datetime):
        return int(now_utc.astimezone(timezone.utc).timestamp())
    return int(float(now_utc))


def _as_list(payload: Any) -> list[Any]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "events", "markets", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return [payload]
    return []


def _first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _outcome_label(outcome: Any) -> str:
    if isinstance(outcome, dict):
        return _clean_str(_first(outcome, "name", "label", "outcome", "title"))
    return _clean_str(outcome)


def _clean_str(value: Any) -> str:
    return "" if value is None else str(value).strip()
