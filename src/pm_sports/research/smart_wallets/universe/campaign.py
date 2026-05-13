"""Bounded universe-scale smart-wallet campaign runner.

Safety contract: public/read-only GET endpoints plus local files only. No auth,
private keys, signing, orders, cancellations, broker, execution, paper/live
trading, or copy-trading.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from pm_sports.research.smart_wallets.client import SmartWalletDataClient, SmartWalletDataError
from pm_sports.research.smart_wallets.schemas import parse_trades_response
from pm_sports.research.smart_wallets.universe.aggregation import build_universe_outputs, write_universe_feature_outputs
from pm_sports.research.smart_wallets.universe.discovery import DiscoveryConfig, discover_markets, selected_condition_ids
from pm_sports.research.smart_wallets.universe.reports import SAFETY_TEXT, write_universe_conclusions
from pm_sports.research.smart_wallets.universe.store import UniverseStore, now_iso, read_table, write_table

MAX_PAGE_SIZE = 1_000
MAX_MARKET_TRADE_PAGES = 25
MAX_MARKET_TRADES = 25_000
MAX_TARGET_WALLETS = 250_000
MAX_MARKETS = 10_000
DEFAULT_CACHE_DIR = "data/cache/smart_wallets/universe_scale"


@dataclass(slots=True)
class UniverseCampaignConfig:
    output_dir: str | Path = "data/reports/smart_wallets"
    campaign_dir: str | Path | None = None
    market_source: str = "both"
    categories: list[str] = field(default_factory=list)
    max_markets: int = 500
    min_volume: float = 0.0
    include_closed: bool = False
    target_wallets: int = 100_000
    trade_page_size: int = 1_000
    max_market_trade_pages: int = 4
    max_market_trades: int = 4_000
    sleep_seconds: float = 0.25
    resume: bool = False
    use_cache: bool = False
    cache_dir: str | Path = DEFAULT_CACHE_DIR
    taker_only: bool = False
    project_root: str | Path = "."
    gamma_timeout: float = 20.0
    client: SmartWalletDataClient | None = None


@dataclass(slots=True)
class MarketTradeFetchResult:
    condition_id: str
    trades: list[dict[str, Any]]
    status: str
    pages_fetched: int = 0
    pages_failed: int = 0
    failed_page: int | None = None
    failed_offset: int | None = None
    stop_reason: str = "not_started"
    partial: bool = False
    api_errors: list[dict[str, Any]] = field(default_factory=list)
    pagination_offset_cap_detected: bool = False


def run_universe_campaign(config: UniverseCampaignConfig) -> dict[str, Any]:
    """Run a bounded universe-scale collection + aggregation campaign."""
    cfg = _bounded_config(config)
    campaign_dir = Path(cfg.campaign_dir) if cfg.campaign_dir else Path(cfg.output_dir) / f"universe_scale_{utc_timestamp_for_path()}"
    campaign_dir.mkdir(parents=True, exist_ok=True)
    store = UniverseStore(campaign_dir, resume=cfg.resume)
    checkpoint = store.load_checkpoint() if cfg.resume else {}
    started_at = str(checkpoint.get("started_at") or now_iso())
    start_monotonic = time.monotonic()

    discovered, discovery_meta = discover_markets(
        DiscoveryConfig(
            project_root=cfg.project_root,
            market_source=cfg.market_source,
            categories=cfg.categories,
            max_markets=cfg.max_markets,
            min_volume=cfg.min_volume,
            include_closed=cfg.include_closed,
            output_dir=campaign_dir,
            gamma_timeout=cfg.gamma_timeout,
        )
    )
    store.write_discovered_markets(discovered)
    condition_ids = selected_condition_ids(discovered, max_markets=cfg.max_markets)

    market_rows = _load_existing_market_summary(campaign_dir) if cfg.resume else []
    errors = _load_existing_errors(campaign_dir) if cfg.resume else []
    processed_conditions = {str(row.get("condition_id")) for row in market_rows if str(row.get("status", "")).lower() in {"succeeded", "partial", "failed"}}
    existing_trades = store.read_trade_chunks() if cfg.resume else pd.DataFrame()
    unique_wallets: set[str] = set()
    if not existing_trades.empty and "proxy_wallet" in existing_trades.columns:
        unique_wallets.update(str(value) for value in existing_trades["proxy_wallet"].dropna().astype(str).tolist() if str(value).strip())

    client = cfg.client or SmartWalletDataClient()
    api_error_counter: Counter[str] = Counter()
    pagination_caps = int(checkpoint.get("pagination_offset_caps_detected", 0) or 0)
    target_reached = len(unique_wallets) >= cfg.target_wallets

    for market_index, condition_id in enumerate(condition_ids, start=1):
        if target_reached:
            break
        if cfg.resume and condition_id in processed_conditions:
            continue
        print(f"[{market_index}/{len(condition_ids)}] fetching public /trades market={condition_id}")
        result = fetch_market_trades(
            condition_id=condition_id,
            client=client,
            page_size=cfg.trade_page_size,
            max_pages=cfg.max_market_trade_pages,
            max_trades=cfg.max_market_trades,
            sleep_seconds=cfg.sleep_seconds,
            use_cache=cfg.use_cache,
            cache_dir=cfg.cache_dir,
            taker_only=cfg.taker_only,
        )
        for error in result.api_errors:
            key = str(error.get("status_code") or error.get("status") or type(error).__name__)
            api_error_counter[key] += 1
            errors.append(
                {
                    "condition_id": condition_id,
                    "market_index": market_index,
                    "page_index": error.get("page_index", result.failed_page),
                    "offset": error.get("offset", result.failed_offset),
                    "status": error.get("status_code", ""),
                    "error": error.get("error", ""),
                    "message": error.get("message", ""),
                }
            )
        if result.pagination_offset_cap_detected:
            pagination_caps += 1

        append_stats = store.append_trades(result.trades, condition_id=condition_id, market_index=market_index) if result.trades else {"input_rows": 0, "new_rows": 0, "duplicate_rows": 0, "chunk_path": ""}
        if result.trades:
            for row in result.trades:
                wallet = str(row.get("proxy_wallet") or "").strip()
                if wallet:
                    unique_wallets.add(wallet)
        market_row = {
            "condition_id": condition_id,
            "market_index": market_index,
            "status": result.status,
            "partial": bool(result.partial),
            "pages_fetched": result.pages_fetched,
            "pages_failed": result.pages_failed,
            "failed_page": result.failed_page if result.failed_page is not None else "",
            "failed_offset": result.failed_offset if result.failed_offset is not None else "",
            "stop_reason": result.stop_reason,
            "trades_fetched_raw": len(result.trades),
            "trades_written_new": append_stats.get("new_rows", 0),
            "duplicate_trades_skipped_global": append_stats.get("duplicate_rows", 0),
            "chunk_path": append_stats.get("chunk_path", ""),
            "unique_wallets_after_market": len(unique_wallets),
            "pagination_offset_cap_detected": bool(result.pagination_offset_cap_detected),
        }
        market_rows.append(market_row)
        market_summary = pd.DataFrame(market_rows)
        store.write_market_summary(market_summary)
        store.write_errors(errors)
        target_reached = len(unique_wallets) >= cfg.target_wallets
        store.save_checkpoint(
            {
                "started_at": started_at,
                "campaign_dir": str(campaign_dir),
                "processed_condition_ids": list(dict.fromkeys([str(row.get("condition_id")) for row in market_rows])),
                "last_condition_id": condition_id,
                "markets_attempted": len(market_rows),
                "total_unique_wallets_so_far": len(unique_wallets),
                "target_wallets": cfg.target_wallets,
                "target_reached": target_reached,
                "pagination_offset_caps_detected": pagination_caps,
            }
        )
        print(
            f"  status={result.status} raw_trades={len(result.trades)} new_trades={append_stats.get('new_rows', 0)} "
            f"unique_wallets={len(unique_wallets)} stop={result.stop_reason}"
        )
        if cfg.sleep_seconds > 0:
            time.sleep(cfg.sleep_seconds)

    trades, trades_path = store.finalize_trades()
    market_summary = pd.DataFrame(market_rows)
    if market_summary.empty:
        store.write_market_summary(market_summary)
    store.write_wallets_raw(trades)
    store.write_errors(errors)

    outputs = build_universe_outputs(trades, market_summary=market_summary, discovered_markets=discovered)
    feature_paths = write_universe_feature_outputs(outputs, campaign_dir)
    table_paths = {"universe_trades": trades_path, **feature_paths}
    if store.backend == "parquet":
        parquet_feature_paths = {
            "universe_market_features": campaign_dir / "smart_wallet_universe_market_features.parquet",
            "universe_wallet_features": campaign_dir / "smart_wallet_universe_wallet_features.parquet",
            "universe_strategy_features": campaign_dir / "smart_wallet_universe_strategy_features.parquet",
            "universe_watchlist": campaign_dir / "smart_wallet_universe_watchlist.parquet",
        }
        for key, path in parquet_feature_paths.items():
            frame_key = key.replace("universe_", "")
            if frame_key == "wallet_features":
                frame = outputs["wallet_features"]
            elif frame_key == "strategy_features":
                frame = outputs["strategy_features"]
            elif frame_key == "market_features":
                frame = outputs["market_features"]
            elif frame_key == "watchlist":
                frame = outputs["watchlist"]
            else:
                frame = pd.DataFrame()
            write_table(frame, path, backend="parquet")
        table_paths.update(parquet_feature_paths)
    duckdb_path = store.write_duckdb_catalog(table_paths)

    elapsed = time.monotonic() - start_monotonic
    metadata = build_campaign_metadata(
        cfg,
        campaign_dir=campaign_dir,
        discovered=discovered,
        discovery_meta=discovery_meta,
        market_summary=market_summary,
        trades=outputs["trades"],
        wallet_features=outputs["wallet_features"],
        strategy_features=outputs["strategy_features"],
        watchlist=outputs["watchlist"],
        errors=errors,
        started_at=started_at,
        elapsed_seconds=elapsed,
        pagination_offset_caps_detected=pagination_caps,
        api_error_counter=api_error_counter,
        trades_path=trades_path,
        duckdb_path=duckdb_path,
    )
    store.write_metadata(metadata)
    write_universe_conclusions(
        campaign_dir,
        metadata=metadata,
        market_summary=market_summary,
        wallet_features=outputs["wallet_features"],
        strategy_features=outputs["strategy_features"],
        watchlist=outputs["watchlist"],
    )
    store.save_checkpoint({**metadata, "completed": True})
    return {
        "campaign_dir": campaign_dir,
        "metadata": metadata,
        "market_summary": market_summary,
        "trades": outputs["trades"],
        "wallet_features": outputs["wallet_features"],
        "strategy_features": outputs["strategy_features"],
        "watchlist": outputs["watchlist"],
        "errors": errors,
        "paths": {"trades": trades_path, **feature_paths, "duckdb": duckdb_path},
    }


def fetch_market_trades(
    *,
    condition_id: str,
    client: SmartWalletDataClient,
    page_size: int,
    max_pages: int,
    max_trades: int,
    sleep_seconds: float,
    use_cache: bool,
    cache_dir: str | Path,
    taker_only: bool,
) -> MarketTradeFetchResult:
    """Fetch bounded public /trades pages for one market."""
    page_size = _bounded_int(page_size, default=MAX_PAGE_SIZE, minimum=1, maximum=MAX_PAGE_SIZE)
    max_pages = _bounded_int(max_pages, default=4, minimum=0, maximum=MAX_MARKET_TRADE_PAGES)
    max_trades = _bounded_int(max_trades, default=4_000, minimum=0, maximum=MAX_MARKET_TRADES)
    if max_pages <= 0 or max_trades <= 0:
        return MarketTradeFetchResult(condition_id=condition_id, trades=[], status="skipped", stop_reason="zero_page_or_trade_cap")

    trades: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    pages_fetched = 0
    pages_failed = 0
    failed_page: int | None = None
    failed_offset: int | None = None
    stop_reason = "max_pages"
    partial = False
    pagination_cap = False

    for page_index in range(max_pages):
        if len(trades) >= max_trades:
            stop_reason = "max_market_trades"
            break
        offset = page_index * page_size
        limit = min(page_size, max_trades - len(trades))
        try:
            payload = _cached_or_fetch_trades_payload(
                client,
                condition_id=condition_id,
                limit=limit,
                offset=offset,
                taker_only=taker_only,
                use_cache=use_cache,
                cache_dir=cache_dir,
            )
            page_trades = parse_trades_response(payload)
        except SmartWalletDataError as exc:
            pages_failed += 1
            failed_page = page_index + 1
            failed_offset = offset
            error_meta = exc.to_metadata()
            error_meta.update({"page_index": failed_page, "offset": offset, "error": type(exc).__name__})
            errors.append(error_meta)
            if page_index == 0:
                return MarketTradeFetchResult(
                    condition_id=condition_id,
                    trades=[],
                    status="failed",
                    pages_fetched=pages_fetched,
                    pages_failed=pages_failed,
                    failed_page=failed_page,
                    failed_offset=failed_offset,
                    stop_reason="page_1_failed",
                    partial=False,
                    api_errors=errors,
                    pagination_offset_cap_detected=False,
                )
            partial = True
            status = int(error_meta.get("status_code") or 0)
            pagination_cap = status in {400, 404, 416, 422} and offset > 0
            stop_reason = "page_n_failed_partial_preserved"
            break
        except Exception as exc:
            pages_failed += 1
            failed_page = page_index + 1
            failed_offset = offset
            error_meta = {
                "page_index": failed_page,
                "offset": offset,
                "status_code": "",
                "error": type(exc).__name__,
                "message": str(exc),
            }
            errors.append(error_meta)
            if page_index == 0:
                return MarketTradeFetchResult(
                    condition_id=condition_id,
                    trades=[],
                    status="failed",
                    pages_fetched=pages_fetched,
                    pages_failed=pages_failed,
                    failed_page=failed_page,
                    failed_offset=failed_offset,
                    stop_reason="page_1_failed",
                    partial=False,
                    api_errors=errors,
                    pagination_offset_cap_detected=False,
                )
            partial = True
            stop_reason = "page_n_failed_partial_preserved"
            break
        rows = [_trade_to_dict(trade) for trade in page_trades]
        for row in rows:
            row["condition_id"] = row.get("condition_id") or condition_id
            row["source_collection_status"] = "market_page"
        pages_fetched += 1
        if not rows:
            stop_reason = "empty_page"
            break
        trades.extend(rows)
        if len(rows) < limit:
            stop_reason = "short_page"
            break
        if sleep_seconds > 0 and page_index < max_pages - 1:
            time.sleep(sleep_seconds)
    status = "partial" if partial else "succeeded"
    if not trades and status == "succeeded":
        status = "succeeded"
    return MarketTradeFetchResult(
        condition_id=condition_id,
        trades=trades[:max_trades],
        status=status,
        pages_fetched=pages_fetched,
        pages_failed=pages_failed,
        failed_page=failed_page,
        failed_offset=failed_offset,
        stop_reason=stop_reason,
        partial=partial,
        api_errors=errors,
        pagination_offset_cap_detected=pagination_cap,
    )


def build_campaign_metadata(
    cfg: UniverseCampaignConfig,
    *,
    campaign_dir: Path,
    discovered: pd.DataFrame,
    discovery_meta: dict[str, Any],
    market_summary: pd.DataFrame,
    trades: pd.DataFrame,
    wallet_features: pd.DataFrame,
    strategy_features: pd.DataFrame,
    watchlist: pd.DataFrame,
    errors: list[dict[str, Any]],
    started_at: str,
    elapsed_seconds: float,
    pagination_offset_caps_detected: int,
    api_error_counter: Counter[str],
    trades_path: Path,
    duckdb_path: Path | None,
) -> dict[str, Any]:
    attempted = len(market_summary)
    status = market_summary.get("status", pd.Series(dtype=str)).fillna("").astype(str).str.lower() if not market_summary.empty else pd.Series(dtype=str)
    markets_succeeded = int(status.isin({"succeeded", "partial"}).sum()) if len(status) else 0
    markets_partial = int((status == "partial").sum()) if len(status) else 0
    markets_failed = int((status == "failed").sum()) if len(status) else 0
    total_trades = int(len(trades)) if trades is not None else 0
    total_unique_wallets = int(wallet_features["proxy_wallet"].nunique()) if not wallet_features.empty and "proxy_wallet" in wallet_features.columns else 0
    active_counts = _active_counts(wallet_features)
    tier_counts = watchlist["tier"].value_counts().to_dict() if not watchlist.empty and "tier" in watchlist.columns else {}
    classification_counts = strategy_features["classification"].value_counts().to_dict() if not strategy_features.empty and "classification" in strategy_features.columns else {}
    return {
        "campaign_dir": str(campaign_dir),
        "generated_at": now_iso(),
        "started_at": started_at,
        "elapsed_seconds": round(float(elapsed_seconds), 3),
        "args": _config_to_safe_dict(cfg),
        "market_source": cfg.market_source,
        "categories": list(cfg.categories),
        "max_markets": cfg.max_markets,
        "target_wallets": cfg.target_wallets,
        "target_reached": total_unique_wallets >= cfg.target_wallets,
        "markets_discovered": int(len(discovered)),
        "markets_selected": int(discovered.get("selected_for_collection", pd.Series(dtype=bool)).astype(bool).sum()) if not discovered.empty else 0,
        "markets_attempted": attempted,
        "markets_succeeded": markets_succeeded,
        "markets_partial": markets_partial,
        "markets_failed": markets_failed,
        "total_trades_collected": total_trades,
        "total_unique_wallets": total_unique_wallets,
        **active_counts,
        "watchlist_tier_counts": {str(k): int(v) for k, v in tier_counts.items()},
        "strategy_pattern_counts": {str(k): int(v) for k, v in classification_counts.items()},
        "api_errors_summary": dict(api_error_counter),
        "pagination_offset_caps_detected": int(pagination_offset_caps_detected),
        "throttle_seconds": cfg.sleep_seconds,
        "trade_page_size": cfg.trade_page_size,
        "max_market_trade_pages": cfg.max_market_trade_pages,
        "max_market_trades": cfg.max_market_trades,
        "use_cache": cfg.use_cache,
        "resume": cfg.resume,
        "discovery_metadata": discovery_meta,
        "errors_count": len(errors),
        "trades_path": str(trades_path),
        "duckdb_path": str(duckdb_path) if duckdb_path else "",
        "safety": SAFETY_TEXT,
    }


def _cached_or_fetch_trades_payload(
    client: SmartWalletDataClient,
    *,
    condition_id: str,
    limit: int,
    offset: int,
    taker_only: bool,
    use_cache: bool,
    cache_dir: str | Path,
) -> Any:
    params = {"market": condition_id, "limit": limit, "offset": offset, "takerOnly": bool(taker_only)}
    cache_path = _cache_path(cache_dir, "trades", params)
    if use_cache and cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))
    payload = client.get_trades_payload(condition_id=condition_id, limit=limit, offset=offset, taker_only=taker_only)
    if use_cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(payload, sort_keys=True, default=str), encoding="utf-8")
    return payload


def _cache_path(cache_dir: str | Path, namespace: str, params: dict[str, Any]) -> Path:
    encoded = json.dumps(params, sort_keys=True, default=str).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:24]
    return Path(cache_dir) / namespace / f"{digest}.json"


def _trade_to_dict(trade: Any) -> dict[str, Any]:
    if is_dataclass(trade):
        return asdict(trade)
    if hasattr(trade, "to_dict"):
        return trade.to_dict()
    if isinstance(trade, dict):
        return dict(trade)
    return dict(trade)


def _bounded_config(config: UniverseCampaignConfig) -> UniverseCampaignConfig:
    return UniverseCampaignConfig(
        output_dir=config.output_dir,
        campaign_dir=config.campaign_dir,
        market_source=config.market_source,
        categories=list(config.categories or []),
        max_markets=_bounded_int(config.max_markets, default=500, minimum=1, maximum=MAX_MARKETS),
        min_volume=max(0.0, float(config.min_volume or 0.0)),
        include_closed=bool(config.include_closed),
        target_wallets=_bounded_int(config.target_wallets, default=100_000, minimum=1, maximum=MAX_TARGET_WALLETS),
        trade_page_size=_bounded_int(config.trade_page_size, default=1_000, minimum=1, maximum=MAX_PAGE_SIZE),
        max_market_trade_pages=_bounded_int(config.max_market_trade_pages, default=4, minimum=1, maximum=MAX_MARKET_TRADE_PAGES),
        max_market_trades=_bounded_int(config.max_market_trades, default=4_000, minimum=1, maximum=MAX_MARKET_TRADES),
        sleep_seconds=max(0.0, float(config.sleep_seconds or 0.0)),
        resume=bool(config.resume),
        use_cache=bool(config.use_cache),
        cache_dir=config.cache_dir,
        taker_only=bool(config.taker_only),
        project_root=config.project_root,
        gamma_timeout=max(1.0, float(config.gamma_timeout or 20.0)),
        client=config.client,
    )


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        out = default
    return max(minimum, min(maximum, out))


def _active_counts(wallet_features: pd.DataFrame) -> dict[str, int]:
    counts = {}
    trades = pd.to_numeric(wallet_features.get("total_trades", pd.Series(dtype=float)), errors="coerce").fillna(0) if wallet_features is not None and not wallet_features.empty else pd.Series(dtype=float)
    for threshold in [5, 10, 25, 50, 100]:
        counts[f"active_wallets_ge_{threshold}"] = int((trades >= threshold).sum()) if len(trades) else 0
    return counts


def _config_to_safe_dict(cfg: UniverseCampaignConfig) -> dict[str, Any]:
    return {
        "output_dir": str(cfg.output_dir),
        "campaign_dir": str(cfg.campaign_dir) if cfg.campaign_dir else "",
        "market_source": cfg.market_source,
        "categories": list(cfg.categories or []),
        "max_markets": cfg.max_markets,
        "min_volume": cfg.min_volume,
        "include_closed": cfg.include_closed,
        "target_wallets": cfg.target_wallets,
        "trade_page_size": cfg.trade_page_size,
        "max_market_trade_pages": cfg.max_market_trade_pages,
        "max_market_trades": cfg.max_market_trades,
        "sleep_seconds": cfg.sleep_seconds,
        "resume": cfg.resume,
        "use_cache": cfg.use_cache,
        "cache_dir": str(cfg.cache_dir),
        "taker_only": cfg.taker_only,
        "project_root": str(cfg.project_root),
        "gamma_timeout": cfg.gamma_timeout,
        "client": "provided" if cfg.client is not None else "default",
    }


def _load_existing_market_summary(campaign_dir: Path) -> list[dict[str, Any]]:
    frame = read_table(campaign_dir / "universe_market_collection_summary.csv")
    return frame.to_dict("records") if not frame.empty else []


def _load_existing_errors(campaign_dir: Path) -> list[dict[str, Any]]:
    frame = read_table(campaign_dir / "universe_errors.csv")
    return frame.to_dict("records") if not frame.empty else []


def utc_timestamp_for_path() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
