"""Local price snapshot loading for smart-wallet markout analysis.

No network calls live here. The loader only reads local JSON/JSONL artifacts such
as CLOB orderbook snapshots produced by the repo's read-only collectors.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from pm_sports.research.smart_wallets.schemas import PriceSnapshot


def load_price_snapshots(
    price_source: str | Path = "auto",
    *,
    condition_id: str | None = None,
    search_roots: Iterable[str | Path] | None = None,
) -> tuple[list[PriceSnapshot], dict[str, Any]]:
    """Load compatible local price snapshots from a file, directory, or auto roots."""
    warnings: list[str] = []
    files = _candidate_files(price_source, search_roots=search_roots)
    snapshots: list[PriceSnapshot] = []
    rows_read = 0
    files_loaded: list[str] = []
    for path in files:
        try:
            rows = list(_read_rows(path))
        except Exception as exc:  # noqa: BLE001 - corrupt local artifacts should not crash markout reporting
            warnings.append(f"failed to read {path}: {type(exc).__name__}: {exc}")
            continue
        if not rows:
            continue
        compatible_before = len(snapshots)
        for raw in rows:
            rows_read += 1
            snapshot = price_snapshot_from_raw(raw, raw_path=path, source=_source_label(path))
            if snapshot is None:
                continue
            snapshots.append(snapshot)
        if len(snapshots) > compatible_before:
            files_loaded.append(str(path))
    snapshots = sorted(snapshots, key=lambda item: (_parse_timestamp_seconds(item.timestamp) or 0.0, item.asset_id or item.token_id))
    meta = {
        "price_source": str(price_source),
        "condition_id": condition_id or "",
        "files_considered": len(files),
        "files_loaded": files_loaded,
        "rows_read": rows_read,
        "compatible_snapshots": len(snapshots),
        "warnings": warnings,
        "network_used": False,
    }
    return snapshots, meta


def price_snapshot_from_raw(raw: dict[str, Any], *, raw_path: str | Path | None = None, source: str = "local") -> PriceSnapshot | None:
    if not isinstance(raw, dict):
        return None
    token_id = _as_str(_first(raw, "token_id", "tokenId", "asset_id", "assetId", "asset", "token"))
    asset_id = _as_str(_first(raw, "asset_id", "assetId", "asset", "token_id", "tokenId", "token")) or token_id
    timestamp = _normalize_timestamp(_first(raw, "timestamp", "created_at", "createdAt", "time", "ts", "datetime"))
    if not asset_id or not timestamp:
        return None
    best_bid = _as_optional_float(_first(raw, "best_bid", "bestBid", "bid", "highest_bid"))
    best_ask = _as_optional_float(_first(raw, "best_ask", "bestAsk", "ask", "lowest_ask"))
    bids = _parse_levels(_first(raw, "bids", "buys"))
    asks = _parse_levels(_first(raw, "asks", "sells"))
    if best_bid is None and bids:
        best_bid = max((level["price"] for level in bids), default=None)
    if best_ask is None and asks:
        best_ask = min((level["price"] for level in asks), default=None)
    mid = _as_optional_float(_first(raw, "mid", "midpoint", "market_mid"))
    if mid is None and best_bid is not None and best_ask is not None:
        mid = (best_bid + best_ask) / 2
    spread = _as_optional_float(_first(raw, "spread", "market_spread"))
    if spread is None and best_bid is not None and best_ask is not None:
        spread = best_ask - best_bid
    return PriceSnapshot(
        asset_id=asset_id,
        token_id=token_id or asset_id,
        condition_id=_as_str(_first(raw, "condition_id", "conditionId", "market", "market_id", "marketId")),
        timestamp=timestamp,
        best_bid=best_bid,
        best_ask=best_ask,
        mid=mid,
        spread=spread,
        source=source or "local",
        raw_path=str(raw_path or ""),
    )


def _candidate_files(price_source: str | Path, *, search_roots: Iterable[str | Path] | None) -> list[Path]:
    source = Path(price_source) if str(price_source) != "auto" else None
    if source is not None:
        if source.is_file():
            return [source]
        if source.is_dir():
            return _discover_files_in_dir(source)
        return []
    roots = [Path(root) for root in (search_roots or [])]
    if not roots:
        roots = [Path("data")]
    candidates: list[Path] = []
    for root in roots:
        if root.is_file():
            candidates.append(root)
        elif root.is_dir():
            candidates.extend(_discover_files_in_dir(root))
    return _dedupe_paths(candidates)


def _discover_files_in_dir(root: Path) -> list[Path]:
    patterns = [
        "smart_wallet_price_snapshots.jsonl",
        "price_snapshots.jsonl",
        "**/smart_wallet_price_snapshots.jsonl",
        "**/price_snapshots.jsonl",
        "**/latest.jsonl",
        "**/orderbook_snapshots*.jsonl",
        "**/orderbooks*.jsonl",
        "**/orderbook*.jsonl",
        "**/polymarket_market_ws*.jsonl",
        "**/*market_ws*.jsonl",
        "**/*price*snapshot*.jsonl",
        "**/*orderbook*.json",
    ]
    paths: list[Path] = []
    for pattern in patterns:
        paths.extend(path for path in root.glob(pattern) if path.is_file() and not path.name.endswith(".meta.json"))
    return _dedupe_paths(paths)


def _dedupe_paths(paths: Iterable[Path]) -> list[Path]:
    seen: set[Path] = set()
    result: list[Path] = []
    for path in paths:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        result.append(path)
    return result


def _read_rows(path: Path) -> Iterable[dict[str, Any]]:
    suffixes = "".join(path.suffixes)
    if suffixes.endswith(".jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict):
                yield from _expand_local_snapshot_row(item)
        return
    if path.suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict):
                    yield item
            return
        if isinstance(payload, dict):
            for key in ("data", "snapshots", "orderbooks", "results", "rows"):
                value = payload.get(key)
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            yield item
                    return
            yield payload


def _expand_local_snapshot_row(item: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Expand local websocket wrapper rows into price snapshot-like rows.

    The repo's raw Polymarket market websocket JSONL stores parsed payloads under
    ``raw_json``. Initial orderbook snapshots arrive as a list, while subsequent
    price changes arrive as ``{"price_changes": [...]}``. Keep this limited to
    local file parsing; it does not add any network dependency.
    """
    raw_json = item.get("raw_json")
    if raw_json is None:
        yield item
        return
    received_at = item.get("received_at")
    if isinstance(raw_json, list):
        for raw_item in raw_json:
            if not isinstance(raw_item, dict):
                continue
            row = dict(raw_item)
            row.setdefault("timestamp", received_at)
            yield row
        return
    if not isinstance(raw_json, dict):
        yield item
        return
    timestamp = raw_json.get("timestamp") or received_at
    market = raw_json.get("market")
    price_changes = raw_json.get("price_changes")
    if isinstance(price_changes, list):
        for price_change in price_changes:
            if not isinstance(price_change, dict):
                continue
            row = dict(price_change)
            row.setdefault("timestamp", timestamp)
            if market is not None:
                row.setdefault("market", market)
                row.setdefault("condition_id", market)
            yield row
        return
    row = dict(raw_json)
    row.setdefault("timestamp", timestamp)
    yield row


def _source_label(path: Path) -> str:
    text = str(path)
    if "orderbook" in text:
        return "local_clob_orderbook_snapshot"
    if "price" in text:
        return "local_price_snapshot"
    return "local_snapshot"


def _first(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return None


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _as_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_levels(value: Any) -> list[dict[str, float]]:
    if value is None or value == "":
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
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            price = _as_optional_float(item[0])
            size = _as_optional_float(item[1])
        elif isinstance(item, dict):
            price = _as_optional_float(_first(item, "price", "p"))
            size = _as_optional_float(_first(item, "size", "s", "quantity"))
        else:
            continue
        if price is None or size is None:
            continue
        levels.append({"price": price, "size": size})
    return levels


def _normalize_timestamp(value: Any) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    text = str(value).strip()
    if not text:
        return ""
    number = _as_optional_float(text)
    if number is not None and text.replace(".", "", 1).isdigit():
        if number > 10_000_000_000:
            number = number / 1000
        return datetime.fromtimestamp(number, tz=timezone.utc).isoformat()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return str(value).strip()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _parse_timestamp_seconds(value: str) -> float | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()
