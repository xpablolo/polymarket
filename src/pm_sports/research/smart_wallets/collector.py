"""Collection helpers for public smart-wallet market research.

The collector intentionally stays research-only and bounded: public GET calls,
explicit page limits, optional local JSON cache, and no auth/trading side effects.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.research.smart_wallets.client import SmartWalletDataClient, SmartWalletDataError
from pm_sports.research.smart_wallets.schemas import (
    MarketPosition,
    WalletTrade,
    parse_market_positions_response,
    parse_trades_response,
)

DEFAULT_TOP_WALLETS = 50
DEFAULT_MAX_POSITION_PAGES = 3
DEFAULT_POSITION_PAGE_SIZE = 500
DEFAULT_TRADE_PAGE_SIZE = 1000
DEFAULT_MAX_TRADES_PER_WALLET = 1000
DEFAULT_MAX_TRADE_PAGES_PER_WALLET = 1
DEFAULT_MAX_MARKET_TRADE_PAGES = 3
DEFAULT_MAX_MARKET_TRADES = 3000
DEFAULT_SAFE_WALLET_CAP = 50
DEFAULT_LARGE_SCAN_WALLET_CAP = 500
MAX_PAGE_SIZE = 1000
MAX_POSITION_PAGES = 100
MAX_TRADE_PAGES_PER_WALLET = 100
MAX_MARKET_TRADE_PAGES = 100
MAX_MARKET_TRADES = 100_000
WALLET_SOURCE_OPTIONS = {"positions", "trades", "auto"}
MARKET_TRADES_PAGINATION_STOPPED_ON_HTTP_ERROR = "MARKET_TRADES_PAGINATION_STOPPED_ON_HTTP_ERROR"


@dataclass(slots=True)
class SmartWalletMarketDataset:
    condition_id: str
    positions: list[MarketPosition] = field(default_factory=list)
    trades: list[WalletTrade] = field(default_factory=list)
    selected_proxy_wallets: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def __getitem__(self, key: str) -> Any:
        return self.as_dict()[key]

    def as_dict(self) -> dict[str, Any]:
        return {
            "condition_id": self.condition_id,
            "positions": [asdict(position) for position in self.positions],
            "trades": [asdict(trade) for trade in self.trades],
            "selected_proxy_wallets": list(self.selected_proxy_wallets),
            "meta": dict(self.meta),
        }


@dataclass(slots=True)
class _MarketTradePaginationResult:
    trades: list[WalletTrade] = field(default_factory=list)
    pages_fetched: int = 0
    pages_failed: int = 0
    failed_page: int | None = None
    failed_offset: int | None = None
    failed_limit: int | None = None
    stop_reason: str = "not_requested"
    http_error_sample: dict[str, Any] = field(default_factory=dict)
    partial: bool = False


def collect_market_smart_wallets(
    condition_id: str,
    top_wallets: int = DEFAULT_TOP_WALLETS,
    sort_by: str = "TOTAL_PNL",
    include_trades: bool = True,
    taker_only: bool = True,
    *,
    max_position_pages: int = DEFAULT_MAX_POSITION_PAGES,
    position_page_size: int = DEFAULT_POSITION_PAGE_SIZE,
    trade_page_size: int = DEFAULT_TRADE_PAGE_SIZE,
    max_trades_per_wallet: int = DEFAULT_MAX_TRADES_PER_WALLET,
    max_trade_pages_per_wallet: int = DEFAULT_MAX_TRADE_PAGES_PER_WALLET,
    sleep_seconds: float = 0.0,
    allow_large_scan: bool = False,
    use_cache: bool = False,
    cache_dir: str | Path = "data/cache/smart_wallets",
    sort_direction: str = "DESC",
    status: str = "ALL",
    fail_fast: bool = False,
    wallet_source: str = "auto",
    max_market_trade_pages: int = DEFAULT_MAX_MARKET_TRADE_PAGES,
    max_market_trades: int = DEFAULT_MAX_MARKET_TRADES,
    client: SmartWalletDataClient | None = None,
) -> SmartWalletMarketDataset:
    """Collect public market-position rows and optional public trade rows.

    Large scans are explicit. Requests above 50 wallets are capped unless
    ``allow_large_scan`` is set, and even then a default safety cap of 500 unique
    wallet profiles prevents silent unbounded collection.
    """
    warnings: list[str] = []
    requested_top_wallets = max(0, int(top_wallets or 0))
    safety_cap = DEFAULT_LARGE_SCAN_WALLET_CAP if allow_large_scan else DEFAULT_SAFE_WALLET_CAP
    capped_by_safety = requested_top_wallets > safety_cap
    effective_top_wallets = min(requested_top_wallets, safety_cap)
    if requested_top_wallets > DEFAULT_SAFE_WALLET_CAP and not allow_large_scan:
        warnings.append(
            f"top_wallets={requested_top_wallets} requested without allow_large_scan; capped to {DEFAULT_SAFE_WALLET_CAP}."
        )
        _progress(f"Warning: {warnings[-1]}")
    elif capped_by_safety:
        warnings.append(
            f"top_wallets={requested_top_wallets} exceeds large-scan safety max {DEFAULT_LARGE_SCAN_WALLET_CAP}; capped to {DEFAULT_LARGE_SCAN_WALLET_CAP}."
        )
        _progress(f"Warning: {warnings[-1]}")

    effective_position_pages = _bounded_int(max_position_pages, default=DEFAULT_MAX_POSITION_PAGES, minimum=0, maximum=MAX_POSITION_PAGES, name="max_position_pages", warnings=warnings)
    effective_position_page_size = _bounded_int(position_page_size, default=DEFAULT_POSITION_PAGE_SIZE, minimum=1, maximum=MAX_PAGE_SIZE, name="position_page_size", warnings=warnings)
    effective_trade_page_size = _bounded_int(trade_page_size, default=DEFAULT_TRADE_PAGE_SIZE, minimum=1, maximum=MAX_PAGE_SIZE, name="trade_page_size", warnings=warnings)
    effective_max_trades = _bounded_int(max_trades_per_wallet, default=DEFAULT_MAX_TRADES_PER_WALLET, minimum=0, maximum=100_000, name="max_trades_per_wallet", warnings=warnings)
    effective_trade_pages = _bounded_int(max_trade_pages_per_wallet, default=DEFAULT_MAX_TRADE_PAGES_PER_WALLET, minimum=0, maximum=MAX_TRADE_PAGES_PER_WALLET, name="max_trade_pages_per_wallet", warnings=warnings)
    effective_market_trade_pages = _bounded_int(max_market_trade_pages, default=DEFAULT_MAX_MARKET_TRADE_PAGES, minimum=0, maximum=MAX_MARKET_TRADE_PAGES, name="max_market_trade_pages", warnings=warnings)
    effective_max_market_trades = _bounded_int(max_market_trades, default=DEFAULT_MAX_MARKET_TRADES, minimum=0, maximum=MAX_MARKET_TRADES, name="max_market_trades", warnings=warnings)
    sleep_seconds = max(0.0, float(sleep_seconds or 0.0))
    client = client or SmartWalletDataClient()
    wallet_source_requested = str(wallet_source or "auto").strip().lower()
    if wallet_source_requested not in WALLET_SOURCE_OPTIONS:
        warnings.append(f"wallet_source={wallet_source_requested!r} invalid; using auto.")
        wallet_source_requested = "auto"
    wallet_source_effective = wallet_source_requested

    raw_positions: list[MarketPosition] = []
    selected_wallets: list[str] = []
    position_pages_fetched = 0
    positions_empty_page = False
    position_stop_reason = "top_wallets_zero" if effective_top_wallets <= 0 else ("wallet_source_trades" if wallet_source_requested == "trades" else "not_started")
    cache_stats = {"hits": 0, "misses": 0, "writes": 0, "paths": []}
    market_trade_pages_fetched = 0
    market_trade_pages_failed = 0
    market_trade_failed_page: int | None = None
    market_trade_failed_offset: int | None = None
    market_trade_failed_limit: int | None = None
    market_trade_failed_status_code: int | None = None
    market_trade_stop_reason = "not_requested"
    market_trade_http_error_sample: dict[str, Any] = {}
    partial_market_trade_collection = False
    market_trades_discovered = 0
    positions_empty_used_trades_fallback = False
    market_discovery_trades: list[WalletTrade] = []

    if wallet_source_requested in {"positions", "auto"} and effective_top_wallets > 0 and effective_position_pages > 0:
        for page_index in range(effective_position_pages):
            offset = page_index * effective_position_page_size
            _progress(
                f"Fetching public market positions page {page_index + 1}/{effective_position_pages} "
                f"for {condition_id} sorted by {sort_by}..."
            )
            payload = _cached_or_fetch_market_positions_payload(
                client,
                condition_id=condition_id,
                status=status,
                sort_by=sort_by,
                sort_direction=sort_direction,
                limit=effective_position_page_size,
                offset=offset,
                use_cache=use_cache,
                cache_dir=cache_dir,
                cache_stats=cache_stats,
            )
            page_positions = parse_market_positions_response(payload)
            position_pages_fetched += 1
            if not page_positions:
                positions_empty_page = True
                position_stop_reason = "empty_page"
                break
            raw_positions.extend(page_positions)
            selected_wallets = _unique_proxy_wallets(raw_positions, limit=effective_top_wallets)
            if len(selected_wallets) >= effective_top_wallets:
                position_stop_reason = "enough_unique_wallets"
                break
            position_stop_reason = "max_position_pages"
            _sleep_if_needed(sleep_seconds)

    unique_wallets_count = len(_unique_proxy_wallets(raw_positions, limit=10**9))
    selected_wallets = _unique_proxy_wallets(raw_positions, limit=effective_top_wallets)
    selected_wallet_set = set(selected_wallets)
    positions = [position for position in raw_positions if position.proxy_wallet in selected_wallet_set]
    should_discover_wallets_from_trades = bool(
        effective_top_wallets > 0
        and effective_market_trade_pages > 0
        and effective_max_market_trades > 0
        and (
            wallet_source_requested == "trades"
            or (wallet_source_requested == "auto" and include_trades and not raw_positions)
        )
    )
    if should_discover_wallets_from_trades:
        if wallet_source_requested == "auto":
            positions_empty_used_trades_fallback = True
            warnings.append("POSITIONS_EMPTY_USED_TRADES_FALLBACK")
        wallet_source_effective = "trades"
        _progress(f"Discovering wallets from public market trades for {condition_id}...")
        market_trade_result = _fetch_market_level_trades(
            client,
            condition_id=condition_id,
            taker_only=False,
            page_size=effective_trade_page_size,
            max_pages=effective_market_trade_pages,
            max_trades=effective_max_market_trades,
            use_cache=use_cache,
            cache_dir=cache_dir,
            cache_stats=cache_stats,
            sleep_seconds=sleep_seconds,
        )
        market_discovery_trades = market_trade_result.trades
        market_trade_pages_fetched = market_trade_result.pages_fetched
        market_trade_pages_failed = market_trade_result.pages_failed
        market_trade_failed_page = market_trade_result.failed_page
        market_trade_failed_offset = market_trade_result.failed_offset
        market_trade_failed_limit = market_trade_result.failed_limit
        market_trade_stop_reason = market_trade_result.stop_reason
        market_trade_http_error_sample = dict(market_trade_result.http_error_sample)
        market_trade_failed_status_code = market_trade_http_error_sample.get("status_code")
        partial_market_trade_collection = bool(market_trade_result.partial)
        if partial_market_trade_collection:
            warnings.append(MARKET_TRADES_PAGINATION_STOPPED_ON_HTTP_ERROR)
        market_trades_discovered = len(market_discovery_trades)
        selected_wallets = _rank_proxy_wallets_from_trades(market_discovery_trades, limit=effective_top_wallets)
        selected_wallet_set = set(selected_wallets)
        positions = [position for position in raw_positions if position.proxy_wallet in selected_wallet_set]
        unique_wallets_count = len(_rank_proxy_wallets_from_trades(market_discovery_trades, limit=10**9))
    max_pages_reached = bool(
        effective_top_wallets > 0
        and effective_position_pages > 0
        and position_pages_fetched >= effective_position_pages
        and not positions_empty_page
        and len(selected_wallets) < effective_top_wallets
    )

    trades: list[WalletTrade] = []
    trade_seen: set[str] = set()
    trade_pages_fetched = 0
    raw_trades_count = 0
    duplicate_trades_skipped = 0
    trade_errors: list[dict[str, str]] = []
    wallets_trade_failed = 0
    if include_trades and market_discovery_trades and selected_wallets:
        for trade in market_discovery_trades:
            if trade.proxy_wallet not in selected_wallet_set:
                continue
            raw_trades_count += 1
            key = _trade_stable_key(trade)
            if key in trade_seen:
                duplicate_trades_skipped += 1
                continue
            trade_seen.add(key)
            trades.append(trade)
    skip_wallet_trade_fetch = bool(wallet_source_effective == "trades" and market_discovery_trades)
    if include_trades and selected_wallets and not skip_wallet_trade_fetch and effective_max_trades > 0 and effective_trade_pages > 0:
        for index, proxy_wallet in enumerate(selected_wallets, start=1):
            wallet_unique_trades = 0
            for page_index in range(effective_trade_pages):
                remaining = max(0, effective_max_trades - wallet_unique_trades)
                if remaining <= 0:
                    break
                limit = min(effective_trade_page_size, remaining)
                offset = page_index * effective_trade_page_size
                try:
                    _progress(
                        f"Fetching public trades wallet {index}/{len(selected_wallets)} page {page_index + 1}/{effective_trade_pages} "
                        f"for wallet {proxy_wallet[:10]}..."
                    )
                    payload = _cached_or_fetch_trades_payload(
                        client,
                        condition_id=condition_id,
                        proxy_wallet=proxy_wallet,
                        taker_only=taker_only,
                        limit=limit,
                        offset=offset,
                        use_cache=use_cache,
                        cache_dir=cache_dir,
                        cache_stats=cache_stats,
                    )
                    page_trades = parse_trades_response(payload)
                    trade_pages_fetched += 1
                    raw_trades_count += len(page_trades)
                    if not page_trades:
                        break
                    for trade in page_trades:
                        key = _trade_stable_key(trade)
                        if key in trade_seen:
                            duplicate_trades_skipped += 1
                            continue
                        trade_seen.add(key)
                        trades.append(trade)
                        wallet_unique_trades += 1
                        if wallet_unique_trades >= effective_max_trades:
                            break
                    if len(page_trades) < limit:
                        break
                    _sleep_if_needed(sleep_seconds)
                except Exception as exc:  # noqa: BLE001 - wallet-level failures should not kill the full research run by default
                    wallets_trade_failed += 1
                    warning = f"trade collection failed for wallet {proxy_wallet}: {type(exc).__name__}: {exc}"
                    warnings.append(warning)
                    trade_errors.append({"proxy_wallet": proxy_wallet, "type": type(exc).__name__, "message": str(exc)})
                    _progress(f"Warning: {warning}")
                    if fail_fast:
                        raise
                    break

    meta = {
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "condition_id": condition_id,
        "top_wallets_requested": requested_top_wallets,
        "top_wallets_effective": effective_top_wallets,
        "allow_large_scan": bool(allow_large_scan),
        "safe_wallet_cap": safety_cap,
        "capped_by_safety": bool(capped_by_safety),
        "sort_by": sort_by,
        "sort_direction": sort_direction,
        "status": status,
        "include_trades": bool(include_trades),
        "taker_only": bool(taker_only),
        "wallet_source_requested": wallet_source_requested,
        "wallet_source_effective": wallet_source_effective,
        "max_position_pages": effective_position_pages,
        "position_page_size": effective_position_page_size,
        "pages_fetched": position_pages_fetched,
        "raw_positions_count": len(raw_positions),
        "unique_wallets_count": unique_wallets_count,
        "selected_wallets_count": len(selected_wallets),
        "selected_proxy_wallets": selected_wallets,
        "positions_count": len(positions),
        "position_stop_reason": position_stop_reason,
        "max_pages_reached": bool(max_pages_reached),
        "position_empty_page_reached": bool(positions_empty_page),
        "trade_page_size": effective_trade_page_size,
        "max_trades_per_wallet": effective_max_trades,
        "max_trade_pages_per_wallet": effective_trade_pages,
        "max_market_trade_pages": effective_market_trade_pages,
        "max_market_trades": effective_max_market_trades,
        "market_trade_pages_requested": effective_market_trade_pages,
        "market_trade_pages_fetched": market_trade_pages_fetched,
        "market_trade_pages_failed": market_trade_pages_failed,
        "market_trade_failed_page": market_trade_failed_page,
        "market_trade_failed_offset": market_trade_failed_offset,
        "market_trade_failed_limit": market_trade_failed_limit,
        "market_trade_failed_status_code": market_trade_failed_status_code,
        "market_trade_stop_reason": market_trade_stop_reason,
        "market_trade_http_error_sample": market_trade_http_error_sample,
        "partial_market_trade_collection": partial_market_trade_collection,
        "market_trades_discovered": market_trades_discovered,
        "positions_empty_used_trades_fallback": bool(positions_empty_used_trades_fallback),
        "trade_pages_fetched": trade_pages_fetched,
        "raw_trades_count": raw_trades_count,
        "trades_count": len(trades),
        "duplicate_trades_skipped": duplicate_trades_skipped,
        "wallets_trade_failed": wallets_trade_failed,
        "trade_errors": trade_errors,
        "sleep_seconds": sleep_seconds,
        "use_cache": bool(use_cache),
        "cache_dir": str(cache_dir),
        "cache": cache_stats,
        "warnings": warnings,
        "safety": "public read-only GET endpoints only; no auth, signing, orders, cancellations, wallet keys, broker, execution, copy-trading, or paper integration",
    }
    return SmartWalletMarketDataset(
        condition_id=condition_id,
        positions=positions,
        trades=trades,
        selected_proxy_wallets=selected_wallets,
        meta=meta,
    )


def _unique_proxy_wallets(positions: list[MarketPosition], *, limit: int) -> list[str]:
    seen: set[str] = set()
    selected: list[str] = []
    for position in positions:
        proxy_wallet = position.proxy_wallet
        if not proxy_wallet or proxy_wallet in seen:
            continue
        seen.add(proxy_wallet)
        selected.append(proxy_wallet)
        if len(selected) >= limit:
            break
    return selected


def _fetch_market_level_trades(
    client: SmartWalletDataClient,
    *,
    condition_id: str,
    taker_only: bool,
    page_size: int,
    max_pages: int,
    max_trades: int,
    use_cache: bool,
    cache_dir: str | Path,
    cache_stats: dict[str, Any],
    sleep_seconds: float,
) -> _MarketTradePaginationResult:
    trades: list[WalletTrade] = []
    pages_fetched = 0
    seen: set[str] = set()
    stop_reason = "max_pages" if max_pages > 0 else "not_requested"
    for page_index in range(max_pages):
        remaining = max(0, max_trades - len(trades))
        if remaining <= 0:
            stop_reason = "max_market_trades"
            break
        limit = min(page_size, remaining)
        offset = page_index * page_size
        _progress(f"Fetching public market trades page {page_index + 1}/{max_pages} for wallet discovery...")
        try:
            payload = _cached_or_fetch_trades_payload(
                client,
                condition_id=condition_id,
                proxy_wallet=None,
                taker_only=taker_only,
                limit=limit,
                offset=offset,
                use_cache=use_cache,
                cache_dir=cache_dir,
                cache_stats=cache_stats,
            )
        except SmartWalletDataError as exc:
            if pages_fetched <= 0:
                raise
            sample = _market_trade_http_error_sample(exc, fallback_offset=offset, fallback_limit=limit)
            status_code = sample.get("status_code")
            _progress(
                "Warning: market trade collection stopped early after "
                f"{pages_fetched} successful pages due to HTTP {status_code if status_code is not None else 'unknown'}."
            )
            return _MarketTradePaginationResult(
                trades=trades,
                pages_fetched=pages_fetched,
                pages_failed=1,
                failed_page=page_index + 1,
                failed_offset=offset,
                failed_limit=limit,
                stop_reason="http_error",
                http_error_sample=sample,
                partial=True,
            )
        page_trades = parse_trades_response(payload)
        pages_fetched += 1
        if not page_trades:
            stop_reason = "empty_page"
            break
        for trade in page_trades:
            key = _trade_stable_key(trade)
            if key in seen:
                continue
            seen.add(key)
            trades.append(trade)
            if len(trades) >= max_trades:
                break
        if len(trades) >= max_trades:
            stop_reason = "max_market_trades"
            break
        if len(page_trades) < limit:
            stop_reason = "short_page"
            break
        _sleep_if_needed(sleep_seconds)
    return _MarketTradePaginationResult(trades=trades, pages_fetched=pages_fetched, stop_reason=stop_reason)


def _market_trade_http_error_sample(
    exc: SmartWalletDataError,
    *,
    fallback_offset: int,
    fallback_limit: int,
) -> dict[str, Any]:
    if hasattr(exc, "to_metadata"):
        sample = exc.to_metadata()
    else:  # pragma: no cover - compatibility with ad-hoc exception subclasses
        sample = {"message": str(exc)}
    sample["endpoint"] = sample.get("endpoint") or "/trades"
    sample["offset"] = sample.get("offset") if sample.get("offset") is not None else int(fallback_offset)
    sample["limit"] = sample.get("limit") if sample.get("limit") is not None else int(fallback_limit)
    body = str(sample.get("response_body_truncated") or "")
    sample["response_body_truncated"] = body[:500]
    return sample


def _rank_proxy_wallets_from_trades(trades: list[WalletTrade], *, limit: int) -> list[str]:
    stats: dict[str, dict[str, float | int]] = {}
    first_seen: dict[str, int] = {}
    for index, trade in enumerate(trades):
        proxy_wallet = trade.proxy_wallet
        if not proxy_wallet:
            continue
        first_seen.setdefault(proxy_wallet, index)
        item = stats.setdefault(proxy_wallet, {"gross_volume": 0.0, "trade_count": 0})
        item["gross_volume"] = float(item["gross_volume"]) + abs(float(trade.size or 0.0) * float(trade.price or 0.0))
        item["trade_count"] = int(item["trade_count"]) + 1
    ranked = sorted(
        stats,
        key=lambda wallet: (
            -float(stats[wallet]["gross_volume"]),
            -int(stats[wallet]["trade_count"]),
            first_seen.get(wallet, 10**9),
            wallet,
        ),
    )
    return ranked[: max(0, int(limit))]


def _cached_or_fetch_market_positions_payload(
    client: SmartWalletDataClient,
    *,
    condition_id: str,
    status: str,
    sort_by: str,
    sort_direction: str,
    limit: int,
    offset: int,
    use_cache: bool,
    cache_dir: str | Path,
    cache_stats: dict[str, Any],
) -> Any:
    cache_key = {
        "endpoint": "/v1/market-positions",
        "condition_id": condition_id,
        "status": status,
        "sort_by": sort_by,
        "sort_direction": sort_direction,
        "limit": int(limit),
        "offset": int(offset),
    }
    if use_cache:
        cached = _read_cache(cache_dir, cache_key, cache_stats=cache_stats)
        if cached is not None:
            return cached
    if hasattr(client, "get_market_positions_payload"):
        payload = client.get_market_positions_payload(condition_id, status=status, sort_by=sort_by, sort_direction=sort_direction, limit=limit, offset=offset)
    else:  # pragma: no cover - compatibility with ad-hoc test clients
        rows = client.get_market_positions(condition_id, status=status, sort_by=sort_by, sort_direction=sort_direction, limit=limit, offset=offset)
        payload = {"data": [_json_safe(row) for row in rows]}
    if use_cache:
        _write_cache(cache_dir, cache_key, payload, cache_stats=cache_stats)
    return payload


def _cached_or_fetch_trades_payload(
    client: SmartWalletDataClient,
    *,
    condition_id: str,
    proxy_wallet: str | None,
    taker_only: bool,
    limit: int,
    offset: int,
    use_cache: bool,
    cache_dir: str | Path,
    cache_stats: dict[str, Any],
) -> Any:
    cache_key = {
        "endpoint": "/trades",
        "condition_id": condition_id,
        "proxy_wallet": proxy_wallet,
        "taker_only": bool(taker_only),
        "limit": int(limit),
        "offset": int(offset),
    }
    if use_cache:
        cached = _read_cache(cache_dir, cache_key, cache_stats=cache_stats)
        if cached is not None:
            return cached
    if hasattr(client, "get_trades_payload"):
        payload = client.get_trades_payload(condition_id=condition_id, proxy_wallet=proxy_wallet, taker_only=taker_only, limit=limit, offset=offset)
    else:  # pragma: no cover - compatibility with ad-hoc test clients
        rows = client.get_trades(condition_id=condition_id, proxy_wallet=proxy_wallet, taker_only=taker_only, limit=limit, offset=offset)
        payload = {"data": [_json_safe(row) for row in rows]}
    if use_cache:
        _write_cache(cache_dir, cache_key, payload, cache_stats=cache_stats)
    return payload


def _cache_path(cache_dir: str | Path, cache_key: dict[str, Any]) -> Path:
    digest = hashlib.sha256(json.dumps(cache_key, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]
    endpoint = str(cache_key.get("endpoint", "cache")).strip("/").replace("/", "_").replace("-", "_") or "cache"
    return Path(cache_dir) / f"{endpoint}_{digest}.json"


def _read_cache(cache_dir: str | Path, cache_key: dict[str, Any], *, cache_stats: dict[str, Any]) -> Any | None:
    path = _cache_path(cache_dir, cache_key)
    if not path.exists():
        cache_stats["misses"] = int(cache_stats.get("misses", 0)) + 1
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cache_stats["misses"] = int(cache_stats.get("misses", 0)) + 1
        return None
    cache_stats["hits"] = int(cache_stats.get("hits", 0)) + 1
    cache_stats.setdefault("paths", []).append(str(path))
    if isinstance(cached, dict) and "payload" in cached:
        return cached.get("payload")
    return cached


def _write_cache(cache_dir: str | Path, cache_key: dict[str, Any], payload: Any, *, cache_stats: dict[str, Any]) -> None:
    path = _cache_path(cache_dir, cache_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "cache_key": cache_key,
        "cached_at": datetime.now(timezone.utc).isoformat(),
        "payload": _json_safe(payload),
    }
    path.write_text(json.dumps(record, indent=2, sort_keys=True, default=str), encoding="utf-8")
    cache_stats["writes"] = int(cache_stats.get("writes", 0)) + 1
    cache_stats.setdefault("paths", []).append(str(path))


def _json_safe(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _trade_stable_key(trade: WalletTrade) -> str:
    parts = [
        trade.transaction_hash,
        trade.proxy_wallet,
        trade.condition_id,
        trade.asset,
        trade.side,
        f"{trade.price:.12g}",
        f"{trade.size:.12g}",
        trade.timestamp,
    ]
    return "|".join(str(part) for part in parts)


def _bounded_int(value: int | None, *, default: int, minimum: int, maximum: int, name: str, warnings: list[str]) -> int:
    try:
        parsed = int(default if value is None else value)
    except (TypeError, ValueError):
        parsed = default
        warnings.append(f"{name} invalid; using default {default}.")
    if parsed < minimum:
        warnings.append(f"{name}={parsed} below minimum {minimum}; using {minimum}.")
        return minimum
    if parsed > maximum:
        warnings.append(f"{name}={parsed} above safety maximum {maximum}; using {maximum}.")
        return maximum
    return parsed


def _sleep_if_needed(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


def _progress(message: str) -> None:
    try:
        from rich.console import Console

        Console().print(f"[cyan]{message}[/cyan]")
    except Exception:  # pragma: no cover - rich is optional at runtime in some smoke envs
        print(message)
