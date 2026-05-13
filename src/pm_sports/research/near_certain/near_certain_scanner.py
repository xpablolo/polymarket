"""Near-certain / near-resolution scanner using public read-only Polymarket data."""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy as CLOBRetryPolicy
from pm_sports.clients.polymarket_gamma import PolymarketGammaClient, RetryPolicy as GammaRetryPolicy
from pm_sports.config import EffectiveConfig
from pm_sports.research.near_certain.near_certain_alpha import assign_alpha_families, why_rejected_detail
from pm_sports.research.near_certain.near_certain_cache import update_cache
from pm_sports.research.near_certain.near_certain_filters import NearCertainConfig, detect_keyword_groups, filter_candidate, hours_to_expiry, load_near_certain_config, safe_json, read_near_certain_raw_config
from pm_sports.research.near_certain.near_certain_reports import write_near_certain_reports
from pm_sports.research.near_certain.near_certain_resolution_risk import score_resolution_risk
from pm_sports.research.near_certain.near_certain_scoring import enrich_fee_aware_return


def run_near_certain_scan(
    *,
    config: EffectiveConfig,
    market_limit: int = 3000,
    orderbook_limit: int = 500,
    min_price: float | None = None,
    max_price: float | None = None,
    min_volume: float | None = None,
    max_days_to_expiry: float | None = None,
    min_net_return: float | None = None,
    disable_cache: bool = False,
    dedupe_window_hours: float = 48.0,
    full_scan: bool = False,
    max_pages: int | None = None,
    page_size: int = 100,
    rate_limit_sleep_ms: int = 0,
    mock: bool = False,
) -> dict[str, Any]:
    scan_started = time.monotonic()
    nc_config = load_near_certain_config(config, overrides={"min_price": min_price, "max_price": max_price, "min_total_volume": min_volume, "max_days_to_expiry": max_days_to_expiry, "min_net_return": min_net_return})
    now = datetime.now(timezone.utc)
    errors: list[dict[str, Any]] = []
    if mock:
        raw_markets = _mock_markets(now)
        download_meta = {
            "markets_requested": market_limit,
            "markets_downloaded": len(raw_markets),
            "pages_fetched": 1,
            "next_cursor_end_status": "mock",
            "partial_scan": False,
        }
    else:
        gamma = PolymarketGammaClient(config.gamma_base_url, timeout=config.data_collection_request_timeout_seconds, retry_policy=GammaRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds))
        raw_markets, download_meta = _download_active_markets(
            gamma,
            market_limit=market_limit,
            errors=errors,
            full_scan=full_scan,
            max_pages=max_pages,
            page_size=page_size,
            rate_limit_sleep_ms=rate_limit_sleep_ms,
        )
    normalized = [normalize_market(m, now=now) for m in raw_markets]
    prebook = [m for m in normalized if _market_prebook_candidate(m, nc_config)]

    orderbook_rows: list[dict[str, Any]] = []
    token_budget = max(0, orderbook_limit)
    if mock:
        book_lookup = _mock_books()
        for market in prebook:
            for token in market["tokens"]:
                if token_budget <= 0:
                    break
                book = book_lookup.get(str(token.get("token_id")), {})
                orderbook_rows.append(_row_from_market_token_book(market, token, book, nc_config, config, now=now))
                token_budget -= 1
    else:
        clob = CLOBReadOnlyClient(config.clob_base_url, timeout=config.data_collection_request_timeout_seconds, retry_policy=CLOBRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds))
        for market in prebook:
            for token in market["tokens"]:
                if token_budget <= 0:
                    break
                token_id = str(token.get("token_id") or "")
                if not token_id:
                    continue
                try:
                    book = clob.get_order_book(token_id)
                except Exception as exc:  # report and keep scanning
                    errors.append({"stage": "clob_book", "token_id": token_id, "type": type(exc).__name__, "message": str(exc)})
                    book = {}
                orderbook_rows.append(_row_from_market_token_book(market, token, book, nc_config, config, now=now))
                token_budget -= 1
            if token_budget <= 0:
                break

    candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for row in orderbook_rows:
        accepted, reason = filter_candidate(row, nc_config)
        row["filter_reason"] = reason
        row["rejection_reason"] = "" if accepted else reason
        row.update(score_resolution_risk(row))
        if accepted:
            # Filter rejects are hard rejects; risk scoring can still downgrade to WATCH/REVIEW.
            candidates.append(row)
        else:
            row["recommendation"] = "REJECT" if reason not in {"EXPIRY_MISSING_REVIEW"} else "REVIEW_MANUALLY"
            row["why_rejected_detail"] = why_rejected_detail(row, nc_config)
            rejected.append(row)
    assign_alpha_families(orderbook_rows, nc_config)
    for row in rejected:
        row["why_rejected_detail"] = why_rejected_detail(row, nc_config)

    raw_nc_config = read_near_certain_raw_config(config.config_path)
    cache_enabled = bool(raw_nc_config.get("cache_enabled", True))
    cache_path_raw = raw_nc_config.get("cache_path") or "data/cache/near_certain_alert_cache.sqlite"
    cache_path = Path(str(cache_path_raw))
    if not cache_path.is_absolute():
        cache_path = Path.cwd() / cache_path
    effective_disable_cache = disable_cache or not cache_enabled
    cache_meta: dict[str, Any] = {"cache_disabled": effective_disable_cache, "cache_enabled": not effective_disable_cache, "cache_path": str(cache_path), "dedupe_window_hours": dedupe_window_hours}
    if not effective_disable_cache:
        cache_meta.update(update_cache(candidates, data_dir=config.resolved_data_dir(), dedupe_window_hours=dedupe_window_hours, cache_path=cache_path))

    metrics = {
        "markets_requested": download_meta.get("markets_requested"),
        "pages_fetched": download_meta.get("pages_fetched", 0),
        "next_cursor_end_status": download_meta.get("next_cursor_end_status", ""),
        "partial_scan": download_meta.get("partial_scan", False),
        "runtime_seconds": round(time.monotonic() - scan_started, 3),
        "markets_downloaded": len(raw_markets),
        "markets_normalized": len(normalized),
        "prebook_markets": len(prebook),
        "orderbook_tokens_checked": len(orderbook_rows),
        "candidates": len(candidates),
        "rejected": len(rejected),
        "high_confidence_research": sum(1 for r in candidates if r.get("recommendation") == "HIGH_CONFIDENCE_RESEARCH"),
        "manual_review": sum(1 for r in candidates if r.get("recommendation") == "REVIEW_MANUALLY"),
        "watch": sum(1 for r in candidates if r.get("recommendation") == "WATCH"),
        "errors": len(errors),
    }
    meta = {
        "command": "scan-near-certain",
        "downloaded_at": now.isoformat(),
        "source_endpoints": ["GET Gamma /markets active=true closed=false", "GET CLOB /book?token_id=... public read-only"],
        "parameters": {
            "market_limit": market_limit,
            "orderbook_limit": orderbook_limit,
            "mock": mock,
            "disable_cache": effective_disable_cache,
            "dedupe_window_hours": dedupe_window_hours,
            "full_scan": full_scan,
            "max_pages": max_pages,
            "page_size": page_size,
            "rate_limit_sleep_ms": rate_limit_sleep_ms,
        },
        "near_certain_config": nc_config.__dict__,
        "metrics": metrics,
        "rejection_reasons": dict(Counter(r.get("rejection_reason") for r in rejected)),
        "download": download_meta,
        "errors": errors,
        **cache_meta,
    }
    paths = write_near_certain_reports(rows=candidates, rejected_rows=rejected, meta=meta, config=config, data_dir=config.resolved_data_dir())
    return {"rows": candidates, "rejected_rows": rejected, "metrics": metrics, "paths": paths, "meta": meta}


def run_near_certain_loop(*, config: EffectiveConfig, iterations: int = 6, interval_seconds: float = 1800.0, **scan_kwargs: Any) -> dict[str, Any]:
    summaries = []
    last: dict[str, Any] | None = None
    for idx in range(max(1, iterations)):
        last = run_near_certain_scan(config=config, **scan_kwargs)
        summaries.append({"iteration": idx + 1, **last["metrics"], "latest_csv": str(last["paths"].get("latest_csv"))})
        if idx < iterations - 1 and interval_seconds > 0:
            time.sleep(interval_seconds)
    return {"iterations": summaries, "last": last, "metrics": {"iterations": len(summaries), "last_candidates": (last or {}).get("metrics", {}).get("candidates", 0)}}


def normalize_market(raw: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    outcomes = _parse_jsonish(raw.get("outcomes") or raw.get("shortOutcomes") or [])
    prices = _parse_jsonish(raw.get("outcomePrices") or raw.get("outcome_prices") or [])
    token_ids = _parse_jsonish(raw.get("clobTokenIds") or raw.get("clob_token_ids") or raw.get("tokens") or [])
    if isinstance(token_ids, dict):
        token_ids = list(token_ids.values())
    if isinstance(outcomes, str):
        outcomes = [outcomes]
    if isinstance(prices, str):
        prices = [prices]
    if not isinstance(outcomes, list):
        outcomes = []
    if not isinstance(prices, list):
        prices = []
    if not isinstance(token_ids, list):
        token_ids = []
    tokens = []
    for idx, token_id in enumerate(token_ids):
        if isinstance(token_id, dict):
            tid = token_id.get("token_id") or token_id.get("tokenId") or token_id.get("id")
            outcome = token_id.get("outcome") or (outcomes[idx] if idx < len(outcomes) else f"outcome_{idx}")
        else:
            tid = token_id
            outcome = outcomes[idx] if idx < len(outcomes) else f"outcome_{idx}"
        tokens.append({"token_id": str(tid), "outcome": str(outcome), "outcome_price": _float_or_none(prices[idx] if idx < len(prices) else None)})
    end_time = raw.get("endDate") or raw.get("end_date") or raw.get("endTime") or raw.get("end_time") or raw.get("gameEndTime")
    text_tags = raw.get("tags") or []
    tags = _normalize_tags(text_tags)
    category = _category(raw, tags)
    return {
        "market_id": str(raw.get("conditionId") or raw.get("condition_id") or raw.get("id") or raw.get("market_id") or ""),
        "event_id": str(raw.get("eventId") or raw.get("event_id") or raw.get("seriesId") or raw.get("series_id") or ""),
        "slug": str(raw.get("slug") or ""),
        "question": str(raw.get("question") or raw.get("title") or ""),
        "description": str(raw.get("description") or ""),
        "rules": str(raw.get("rules") or raw.get("resolutionSource") or raw.get("resolution_source") or ""),
        "category": category,
        "tags": ";".join(tags),
        "outcomes": safe_json(outcomes),
        "outcome_prices": safe_json(prices),
        "clob_token_ids": safe_json([t.get("token_id") for t in tokens]),
        "tokens": tokens,
        "start_time": raw.get("startDate") or raw.get("start_time") or raw.get("startTime"),
        "end_time": end_time,
        "hours_to_expiry": hours_to_expiry(end_time, now=now),
        "active": _bool(raw.get("active"), True),
        "closed": _bool(raw.get("closed"), False),
        "enable_order_book": _bool(raw.get("enableOrderBook") if "enableOrderBook" in raw else raw.get("enable_order_book"), True),
        "liquidity": _float_or_zero(raw.get("liquidity") or raw.get("liquidityNum")),
        "volume_24h": _float_or_zero(raw.get("volume24hr") or raw.get("volume_24h") or raw.get("volume24h")),
        "volume": _float_or_zero(raw.get("volume") or raw.get("volumeNum")),
        "raw_json": json.dumps(raw, sort_keys=True, default=str),
    }


def _download_active_markets(
    client: PolymarketGammaClient,
    *,
    market_limit: int,
    errors: list[dict[str, Any]],
    full_scan: bool = False,
    max_pages: int | None = None,
    page_size: int = 100,
    rate_limit_sleep_ms: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    requested = max(0, int(market_limit or 0))
    page_size = max(1, min(int(page_size or 100), 500))
    page_cap = max_pages if max_pages is None else max(1, int(max_pages))
    if not full_scan:
        page_cap = page_cap or max(1, (max(1, requested) + page_size - 1) // page_size)
    offset = 0
    pages_fetched = 0
    end_status = "not_started"
    partial_scan = False
    while requested <= 0 or len(rows) < requested:
        if page_cap is not None and pages_fetched >= page_cap:
            end_status = "max_pages_reached"
            partial_scan = True
            break
        try:
            page = client.list_markets(active="true", closed="false", limit=page_size, offset=offset)
        except Exception as exc:
            errors.append({"stage": "gamma_markets", "type": type(exc).__name__, "message": str(exc), "offset": offset})
            end_status = "partial_error_rate_limited" if _looks_rate_limited(exc) else "partial_error"
            partial_scan = True
            break
        pages_fetched += 1
        if not page:
            end_status = "end_of_results_empty_page"
            break
        for market in page:
            key = str(market.get("conditionId") or market.get("id") or market.get("slug") or id(market))
            if key not in seen:
                seen.add(key)
                rows.append(market)
                if requested > 0 and len(rows) >= requested:
                    end_status = "market_limit_reached"
                    break
        if len(page) < page_size:
            end_status = "end_of_results_short_page"
            break
        if requested > 0 and len(rows) >= requested:
            end_status = "market_limit_reached"
            break
        offset += page_size
        if rate_limit_sleep_ms > 0:
            time.sleep(float(rate_limit_sleep_ms) / 1000.0)
    if end_status == "not_started":
        end_status = "market_limit_reached" if requested > 0 and len(rows) >= requested else "end_of_results"
    return rows, {
        "markets_requested": requested if requested > 0 else None,
        "markets_downloaded": len(rows),
        "pages_fetched": pages_fetched,
        "next_cursor": offset + page_size if end_status in {"market_limit_reached", "max_pages_reached"} else None,
        "next_cursor_end_status": end_status,
        "partial_scan": partial_scan,
        "full_scan": full_scan,
        "page_size": page_size,
        "max_pages": page_cap,
        "rate_limit_sleep_ms": rate_limit_sleep_ms,
    }


def _looks_rate_limited(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return "429" in text or "rate" in text or "too many" in text


def _market_prebook_candidate(market: dict[str, Any], cfg: NearCertainConfig) -> bool:
    if not market.get("active") or market.get("closed") or not market.get("enable_order_book"):
        return False
    category = str(market.get("category") or "other").lower()
    if cfg.include_categories and category not in set(cfg.include_categories):
        return False
    if category in set(cfg.exclude_categories):
        return False
    if float(market.get("volume") or 0) < cfg.min_total_volume:
        return False
    if float(market.get("liquidity") or 0) < cfg.min_liquidity:
        return False
    hours = market.get("hours_to_expiry")
    if hours is None:
        return True
    return cfg.min_hours_to_expiry <= float(hours) <= cfg.max_days_to_expiry * 24


def _row_from_market_token_book(market: dict[str, Any], token: dict[str, Any], book: dict[str, Any], cfg: NearCertainConfig, config: EffectiveConfig, *, now: datetime) -> dict[str, Any]:
    bid, bid_size = _best_level(book.get("bids"), side="bid")
    ask, ask_size = _best_level(book.get("asks"), side="ask")
    spread = (ask - bid) if ask is not None and bid is not None else None
    row = {k: v for k, v in market.items() if k != "tokens"}
    text = " ".join(str(row.get(k) or "") for k in ("question", "description", "rules", "slug", "tags"))
    row.update({
        "outcome": token.get("outcome"),
        "token_id": token.get("token_id"),
        "best_bid": bid,
        "best_bid_size": bid_size,
        "best_ask": ask,
        "best_ask_size": ask_size,
        "spread": spread,
        "depth_top": ask_size or 0.0,
        "side": "BUY_OUTCOME",
        "keyword_groups_detected": safe_json(detect_keyword_groups(text, cfg)),
    })
    return enrich_fee_aware_return(row, config=config, nc_config=cfg)


def _best_level(levels: Any, *, side: str) -> tuple[float | None, float | None]:
    parsed = []
    if isinstance(levels, list):
        for item in levels:
            if isinstance(item, dict):
                price = _float_or_none(item.get("price") or item.get("p"))
                size = _float_or_none(item.get("size") or item.get("s"))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                price = _float_or_none(item[0]); size = _float_or_none(item[1])
            else:
                continue
            if price is not None:
                parsed.append((price, size or 0.0))
    if not parsed:
        return None, None
    return (max(parsed, key=lambda x: x[0]) if side == "bid" else min(parsed, key=lambda x: x[0]))


def _parse_jsonish(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return [v.strip() for v in value.split(",") if v.strip()]
    return value


def _normalize_tags(value: Any) -> list[str]:
    tags = []
    for item in (_parse_jsonish(value) if isinstance(value, str) else value or []):
        if isinstance(item, dict):
            text = item.get("label") or item.get("name") or item.get("slug") or item.get("id")
        else:
            text = item
        if str(text or "").strip():
            tags.append(str(text).strip().lower())
    return tags


def _category(raw: dict[str, Any], tags: list[str]) -> str:
    text = " ".join([str(raw.get("category") or ""), str(raw.get("slug") or ""), str(raw.get("question") or ""), " ".join(tags)]).lower()
    mapping = {
        "sports": ["sports", "sport", "football", "soccer", "nba", "nfl", "mlb", "nhl", "tennis", "ufc"],
        "crypto": ["crypto", "bitcoin", "btc", "ethereum", "eth", "solana"],
        "economics": ["economics", "inflation", "cpi", "fed", "fomc", "unemployment", "gdp"],
        "finance": ["finance", "stock", "nasdaq", "s&p", "dow", "earnings"],
        "politics": ["politics", "election", "trump", "biden", "congress", "senate", "president"],
        "weather": ["weather", "hurricane", "temperature", "rain", "snow", "storm"],
        "culture": ["culture"],
        "entertainment": ["entertainment", "movie", "oscars", "grammy", "music"],
    }
    for cat, words in mapping.items():
        if any(w in text for w in words):
            return cat
    return "other"


def _float_or_none(v: Any) -> float | None:
    try:
        if v in (None, ""):
            return None
        return float(v)
    except Exception:
        return None


def _float_or_zero(v: Any) -> float:
    return _float_or_none(v) or 0.0


def _bool(v: Any, default: bool) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in {"1", "true", "yes", "y"}


def _mock_markets(now: datetime) -> list[dict[str, Any]]:
    end = (now + timedelta(days=3)).isoformat()
    far = (now + timedelta(days=30)).isoformat()
    return [
        {"id": "mock-1", "conditionId": "mock-1", "slug": "mock-cpi-above-official", "question": "Will official CPI be above 3% on May 15?", "description": "Resolves according to official Bureau of Labor Statistics CPI release.", "rules": "Official BLS source and clear threshold.", "category": "economics", "tags": [{"label": "Economics"}], "outcomes": json.dumps(["Yes", "No"]), "outcomePrices": json.dumps(["0.98", "0.02"]), "clobTokenIds": json.dumps(["mock-yes-98", "mock-no-02"]), "endDate": end, "active": True, "closed": False, "enableOrderBook": True, "liquidity": 5000, "volume": 50000, "volume24hr": 2000},
        {"id": "mock-2", "conditionId": "mock-2", "slug": "mock-rumor", "question": "Will a credible rumor be reported by social media?", "description": "May resolve based on rumor.", "rules": "reported by social media", "category": "politics", "outcomes": json.dumps(["Yes", "No"]), "outcomePrices": json.dumps(["0.98", "0.02"]), "clobTokenIds": json.dumps(["mock-ambig-98", "mock-ambig-no"]), "endDate": end, "active": True, "closed": False, "enableOrderBook": True, "liquidity": 2000, "volume": 20000, "volume24hr": 1000},
        {"id": "mock-3", "conditionId": "mock-3", "slug": "mock-far", "question": "Will Bitcoin be above $1 by next month?", "description": "Official Coinbase BTC/USD close.", "rules": "official source threshold", "category": "crypto", "outcomes": json.dumps(["Yes", "No"]), "clobTokenIds": json.dumps(["mock-far-98", "mock-far-no"]), "endDate": far, "active": True, "closed": False, "enableOrderBook": True, "liquidity": 5000, "volume": 50000},
    ]


def _mock_books() -> dict[str, dict[str, Any]]:
    return {
        "mock-yes-98": {"bids": [{"price": "0.979", "size": "200"}], "asks": [{"price": "0.98", "size": "250"}]},
        "mock-no-02": {"bids": [{"price": "0.019", "size": "200"}], "asks": [{"price": "0.02", "size": "250"}]},
        "mock-ambig-98": {"bids": [{"price": "0.979", "size": "200"}], "asks": [{"price": "0.981", "size": "250"}]},
        "mock-ambig-no": {"bids": [{"price": "0.018", "size": "200"}], "asks": [{"price": "0.02", "size": "250"}]},
        "mock-far-98": {"bids": [{"price": "0.979", "size": "200"}], "asks": [{"price": "0.98", "size": "250"}]},
        "mock-far-no": {"bids": [{"price": "0.019", "size": "200"}], "asks": [{"price": "0.02", "size": "250"}]},
    }
