"""Orderbook collection, parsing, and persistence for public read-only CLOB data."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient
from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import (
    NO_FOOTBALL_MARKETS_MESSAGE,
    filters_applied_from_config,
    profile_processed_dir,
    profile_raw_dir,
    profile_reports_dir,
    universe_profile_from_config,
)
from pm_sports.storage import Storage


class OrderBookStore:
    """Compatibility wrapper around the existing Storage facade."""

    def __init__(self, storage: Storage | str | Path = "data") -> None:
        self.storage = storage if isinstance(storage, Storage) else Storage(storage)

    def save(self, snapshots) -> Path:  # type: ignore[no-untyped-def]
        return self.storage.save_orderbooks(snapshots)

    def load(self) -> list[dict[str, Any]]:
        return self.storage.load_orderbooks()


def collect_orderbook_snapshots(
    client: CLOBReadOnlyClient,
    markets: list[dict[str, Any]],
    config: EffectiveConfig,
    *,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch public /book snapshots for token IDs from normalized markets."""
    prepared_markets = prepare_markets_for_orderbooks(markets, config)
    token_records_all = extract_token_records(prepared_markets)
    max_tokens = limit if limit is not None else config.data_collection_clob_snapshot_limit
    token_records = token_records_all[: max(0, max_tokens)]
    snapshots: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for token_record in token_records:
        try:
            raw = client.get_order_book(token_record["token_id"])
            snapshots.append(parse_orderbook(raw, token_record=token_record))
        except Exception as exc:
            errors.append(
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "market_id": token_record.get("market_id", ""),
                    "token_id": token_record.get("token_id", ""),
                }
            )
            snapshots.append(empty_orderbook_snapshot(token_record, error=f"{type(exc).__name__}: {exc}"))

    meta = {
        "downloaded_at": utc_iso(),
        "universe_profile": universe_profile_from_config(config),
        "filters_applied": filters_applied_from_config(config),
        "markets_input": len(markets),
        "markets_available": len(prepared_markets),
        "tokens_available": len(token_records_all),
        "tokens_queried": len(token_records),
        "snapshots_saved": len(snapshots),
        "notices": [NO_FOOTBALL_MARKETS_MESSAGE] if config.data_collection_football_only and not prepared_markets else [],
        "errors": errors,
        "errors_by_type": dict(Counter(err["type"] for err in errors)),
        "effective_config": config.to_dict(),
        "config_hash": config.config_hash,
        "source_endpoints": ["GET /book"],
    }
    return snapshots, meta


def prepare_markets_for_orderbooks(markets: list[dict[str, Any]], config: EffectiveConfig) -> list[dict[str, Any]]:
    """Filter and rank markets before querying public CLOB books.

    This is deliberately not strategy logic. It only improves read-only data
    collection hit-rate by prioritizing liquid/active markets with valid tokens.
    """
    prepared: list[dict[str, Any]] = []
    for market in markets:
        sport = str(market.get("sport", ""))
        if config.data_collection_sports_only and sport == "unknown":
            continue
        if config.data_collection_football_only and sport != "football":
            continue
        if config.data_collection_require_enable_order_book and not market.get("enable_order_book"):
            continue
        if float(market.get("liquidity") or 0.0) < config.data_collection_min_liquidity:
            continue
        if float(market.get("volume_24h") or 0.0) < config.data_collection_min_volume_24h:
            continue
        if not _coerce_token_ids(market.get("clobTokenIds")):
            continue
        prepared.append(market)
    return sorted(prepared, key=lambda item: (float(item.get("volume_24h") or 0.0), float(item.get("liquidity") or 0.0)), reverse=True)


def extract_token_records(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for market in markets:
        token_ids = _coerce_token_ids(market.get("clobTokenIds"))
        outcomes = market.get("outcomes") or []
        if isinstance(outcomes, str):
            try:
                outcomes = json.loads(outcomes)
            except json.JSONDecodeError:
                outcomes = [outcomes]
        for idx, token_id in enumerate(token_ids):
            token = str(token_id).strip()
            if not token:
                continue
            key = (str(market.get("market_id", "")), token)
            if key in seen:
                continue
            seen.add(key)
            outcome = str(outcomes[idx]) if isinstance(outcomes, list) and idx < len(outcomes) else ""
            records.append(
                {
                    "market_id": str(market.get("market_id", "")),
                    "event_id": str(market.get("event_id", "")),
                    "token_id": token,
                    "outcome": outcome,
                    "question": str(market.get("question", "")),
                    "sport": str(market.get("sport", "unknown")),
                    "market_type": str(market.get("market_type", "unknown")),
                    "liquidity": float(market.get("liquidity") or 0.0),
                    "volume_24h": float(market.get("volume_24h") or 0.0),
                    "slug": str(market.get("slug", "")),
                }
            )
    return records


def parse_orderbook(raw: dict[str, Any] | None, *, token_record: dict[str, Any] | None = None) -> dict[str, Any]:
    token_record = token_record or {}
    raw = raw or {}
    bids = parse_levels(raw.get("bids"))
    asks = parse_levels(raw.get("asks"))
    best_bid, bid_size = best_bid_level(bids)
    best_ask, ask_size = best_ask_level(asks)
    mid = (best_bid + best_ask) / 2 if best_bid is not None and best_ask is not None else None
    spread = best_ask - best_bid if best_bid is not None and best_ask is not None else None
    spread_pct = spread / mid if spread is not None and mid and mid > 0 else None
    depth_top = (bid_size or 0.0) + (ask_size or 0.0)
    token_id = str(raw.get("asset_id") or raw.get("token_id") or raw.get("tokenId") or token_record.get("token_id", ""))
    return {
        "timestamp": utc_iso_from_raw(raw.get("timestamp")),
        "market_id": str(token_record.get("market_id") or raw.get("market") or raw.get("market_id") or ""),
        "event_id": str(token_record.get("event_id", "")),
        "token_id": token_id,
        "outcome": str(token_record.get("outcome", "")),
        "question": str(token_record.get("question", "")),
        "sport": str(token_record.get("sport", "unknown")),
        "market_type": str(token_record.get("market_type", "unknown")),
        "liquidity": float(token_record.get("liquidity") or 0.0),
        "volume_24h": float(token_record.get("volume_24h") or 0.0),
        "best_bid": best_bid,
        "best_ask": best_ask,
        "bid_size": bid_size,
        "ask_size": ask_size,
        "mid": mid,
        "spread": spread,
        "spread_pct": spread_pct,
        "bids": bids,
        "asks": asks,
        "depth_top": depth_top,
        "tick_size": as_float_or_none(raw.get("tick_size")),
        "min_order_size": as_float_or_none(raw.get("min_order_size")),
        "has_bid": best_bid is not None,
        "has_ask": best_ask is not None,
        "zero_depth": depth_top <= 0,
        "error": "",
        "raw_json": raw,
    }


def empty_orderbook_snapshot(token_record: dict[str, Any], *, error: str) -> dict[str, Any]:
    snapshot = parse_orderbook({}, token_record=token_record)
    snapshot["error"] = error
    return snapshot


def parse_levels(value: Any) -> list[dict[str, float]]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    levels: list[dict[str, float]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        price = as_float_or_none(item.get("price") or item.get("p"))
        size = as_float_or_none(item.get("size") or item.get("s"))
        if price is None or size is None:
            continue
        levels.append({"price": price, "size": size})
    return levels


def best_bid_level(levels: list[dict[str, float]]) -> tuple[float | None, float | None]:
    if not levels:
        return None, None
    level = max(levels, key=lambda item: item["price"])
    return level["price"], level["size"]


def best_ask_level(levels: list[dict[str, float]]) -> tuple[float | None, float | None]:
    if not levels:
        return None, None
    level = min(levels, key=lambda item: item["price"])
    return level["price"], level["size"]


def save_orderbook_snapshots(snapshots: list[dict[str, Any]], meta: dict[str, Any], data_dir: str | Path) -> dict[str, Path]:
    data_dir = Path(data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    universe_profile = str(meta.get("universe_profile") or "sports_all")
    raw_dir = profile_raw_dir(data_dir, "orderbooks", universe_profile)
    processed_dir = profile_processed_dir(data_dir, "orderbooks", universe_profile)
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    for directory in (raw_dir, processed_dir, reports_dir):
        directory.mkdir(parents=True, exist_ok=True)

    raw_jsonl = raw_dir / f"orderbooks_{stamp}.jsonl"
    prefix = "orderbook_snapshots" if universe_profile == "sports_all" else f"orderbook_snapshots_{universe_profile}"
    processed_jsonl = processed_dir / f"{prefix}_{stamp}.jsonl"
    processed_csv = processed_dir / f"{prefix}_{stamp}.csv"
    latest_jsonl = processed_dir / "latest.jsonl"
    meta_path = reports_dir / f"orderbook_collection_{stamp}.json"

    raw_records = [snapshot.get("raw_json", {}) for snapshot in snapshots]
    write_jsonl(raw_jsonl, raw_records)
    write_jsonl(processed_jsonl, snapshots)
    write_jsonl(latest_jsonl, snapshots)
    write_csv(processed_csv, snapshots)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    sidecars = {
        "raw_jsonl_meta": write_artifact_metadata(raw_jsonl, row_count=len(raw_records), run_meta=meta),
        "processed_jsonl_meta": write_artifact_metadata(processed_jsonl, row_count=len(snapshots), run_meta=meta),
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(snapshots), run_meta=meta),
        "latest_jsonl_meta": write_artifact_metadata(latest_jsonl, row_count=len(snapshots), run_meta=meta),
    }
    return {"raw_jsonl": raw_jsonl, "processed_jsonl": processed_jsonl, "processed_csv": processed_csv, "latest_jsonl": latest_jsonl, "meta": meta_path, **sidecars}


def load_latest_orderbook_snapshots(data_dir: str | Path, universe_profile: str | None = None) -> list[dict[str, Any]]:
    profile = universe_profile or "sports_all"
    paths = [profile_processed_dir(data_dir, "orderbooks", profile) / "latest.jsonl"]
    if profile != "sports_all":
        paths.append(profile_processed_dir(data_dir, "orderbooks", "sports_all") / "latest.jsonl")
    for path in paths:
        if path.exists():
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if profile == "football_only":
                records = [record for record in records if record.get("sport") == "football"]
            return records
    return []


def orderbook_collection_summary(snapshots: list[dict[str, Any]], meta: dict[str, Any], paths: dict[str, Path]) -> str:
    valid_books = sum(1 for snap in snapshots if not snap.get("error") and (snap.get("has_bid") or snap.get("has_ask") or snap.get("raw_json")))
    no_bid = sum(1 for snap in snapshots if not snap.get("has_bid"))
    no_ask = sum(1 for snap in snapshots if not snap.get("has_ask"))
    zero_depth = sum(1 for snap in snapshots if snap.get("zero_depth"))
    return "\n".join(
        [
            "# Orderbook collection",
            "",
            f"config_hash: `{meta.get('config_hash')}`",
            f"universe_profile: `{meta.get('universe_profile', 'sports_all')}`",
            f"downloaded_at: `{meta.get('downloaded_at')}`",
            f"tokens_queried: {meta.get('tokens_queried', 0)}",
            f"valid_books: {valid_books}",
            f"books_with_no_bid: {no_bid}",
            f"books_with_no_ask: {no_ask}",
            f"books_with_zero_depth: {zero_depth}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}"] if meta.get("universe_profile") == "football_only" and meta.get("markets_available", 0) == 0 else []),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "## Errors by type",
            *([f"- {name}: {count}" for name, count in (meta.get("errors_by_type") or {}).items()] or ["- none"]),
        ]
    )


def write_jsonl(path: Path, records) -> None:  # type: ignore[no-untyped-def]
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    rows = [flatten_for_csv(record) for record in records]
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = sorted({key for row in rows for key in row})
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def flatten_for_csv(record: dict[str, Any]) -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    for key, value in record.items():
        if key == "raw_json":
            continue
        if isinstance(value, (list, dict)):
            flattened[key] = json.dumps(value, sort_keys=True, default=str)
        else:
            flattened[key] = value
    return flattened


def _coerce_token_ids(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = [value]
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def as_float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def utc_iso_from_raw(value: Any) -> str:
    if value in (None, ""):
        return utc_iso()
    text = str(value)
    if text.isdigit():
        number = int(text)
        if number > 10_000_000_000:
            number = number / 1000
        return datetime.fromtimestamp(number, tz=timezone.utc).isoformat()
    return text


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


__all__ = [
    "OrderBookStore",
    "collect_orderbook_snapshots",
    "extract_token_records",
    "load_latest_orderbook_snapshots",
    "orderbook_collection_summary",
    "prepare_markets_for_orderbooks",
    "parse_levels",
    "parse_orderbook",
    "save_orderbook_snapshots",
]
