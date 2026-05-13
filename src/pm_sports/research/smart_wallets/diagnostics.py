"""Snapshot coverage diagnostics for smart-wallet markout research.

All diagnostics are local/offline: callers pass already-collected trades and
already-loaded local snapshots. No network calls live here.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.research.smart_wallets.snapshot_manifest import build_required_snapshot_manifest


NO_SNAPSHOTS_LOADED = "NO_SNAPSHOTS_LOADED"
NO_ASSET_INTERSECTION = "NO_ASSET_INTERSECTION"
ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP = "ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP"
ASSET_INTERSECTION_AND_TIME_OVERLAP = "ASSET_INTERSECTION_AND_TIME_OVERLAP"
MISSING_BBO = "MISSING_BBO"
UNKNOWN = "UNKNOWN"
READY_FOR_MARKOUTS = "READY_FOR_MARKOUTS"
COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS = "COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS"
EXTEND_COLLECTION_WINDOW = "EXTEND_COLLECTION_WINDOW"
NO_TRADES_AVAILABLE = "NO_TRADES_AVAILABLE"

DEFAULT_LIST_LIMIT = 20


def diagnose_snapshot_coverage(
    trades: Any,
    snapshots: Any,
    condition_id: str | None = None,
    *,
    list_limit: int = DEFAULT_LIST_LIMIT,
    horizons_seconds: list[int] | None = None,
    pre_buffer_seconds: int = 0,
    post_buffer_seconds: int = 120,
) -> dict[str, Any]:
    """Diagnose whether local snapshots can cover smart-wallet trade markouts.

    ``trades`` and ``snapshots`` may be dataclass lists, dictionaries, or pandas
    DataFrames. The output is intentionally flat enough to serialize to a
    one-row CSV and rich enough to explain the usual zero-markout failure modes.
    """
    trade_rows = _records(trades)
    snapshot_rows = _records(snapshots)
    condition = str(condition_id or "").strip()

    trade_assets = _sorted_unique(_row_value(row, "asset", "asset_id", "token_id", "token") for row in trade_rows)
    snapshot_assets = _snapshot_assets(snapshot_rows)
    snapshot_rows_for_condition = [
        row for row in snapshot_rows if condition and _row_value(row, "condition_id", "conditionId", "market") == condition
    ]
    snapshot_assets_for_condition = _snapshot_assets(snapshot_rows_for_condition)
    asset_intersection = sorted(set(trade_assets).intersection(snapshot_assets))
    missing_trade_assets = sorted(set(trade_assets).difference(snapshot_assets))

    trade_times = [_parse_timestamp(_row_value(row, "timestamp", "trade_timestamp", "created_at", "createdAt")) for row in trade_rows]
    trade_times = [item for item in trade_times if item is not None]
    snapshot_times = [_parse_timestamp(_row_value(row, "timestamp", "snapshot_timestamp", "created_at", "createdAt", "time", "ts")) for row in snapshot_rows]
    snapshot_times = [item for item in snapshot_times if item is not None]
    condition_snapshot_times = [
        _parse_timestamp(_row_value(row, "timestamp", "snapshot_timestamp", "created_at", "createdAt", "time", "ts"))
        for row in snapshot_rows_for_condition
    ]
    condition_snapshot_times = [item for item in condition_snapshot_times if item is not None]

    trade_min = min(trade_times) if trade_times else None
    trade_max = max(trade_times) if trade_times else None
    snapshot_min = min(snapshot_times) if snapshot_times else None
    snapshot_max = max(snapshot_times) if snapshot_times else None
    windows_overlap = _windows_overlap(trade_min, trade_max, snapshot_min, snapshot_max)
    overlap_detail = _overlap_detail(trade_min, trade_max, snapshot_min, snapshot_max)
    relevant_snapshots = _snapshots_for_assets(snapshot_rows, asset_intersection)
    relevant_overlap_snapshots = _snapshots_in_window(relevant_snapshots, trade_min, trade_max)
    relevant_bbo_count = sum(1 for row in relevant_overlap_snapshots if _has_bbo(row))
    relevant_missing_bbo_count = len(relevant_overlap_snapshots) - relevant_bbo_count
    required_manifest = build_required_snapshot_manifest(
        trade_rows,
        horizons_seconds or [60, 300, 900, 3600],
        pre_buffer_seconds=pre_buffer_seconds,
        post_buffer_seconds=post_buffer_seconds,
    )
    required_coverage = _required_coverage_by_asset(required_manifest, snapshot_rows)

    likely_failure_reason = _likely_failure_reason(
        snapshot_rows=snapshot_rows,
        asset_intersection=asset_intersection,
        windows_overlap=windows_overlap,
        relevant_overlap_snapshots=relevant_overlap_snapshots,
        relevant_bbo_count=relevant_bbo_count,
        trade_rows=trade_rows,
    )

    diagnostics: dict[str, Any] = {
        "n_trades": len(trade_rows),
        "n_unique_trade_assets": len(trade_assets),
        "trade_assets": _truncate_list(trade_assets, list_limit),
        "trade_assets_truncated": len(trade_assets) > list_limit,
        "trade_time_min": _iso(trade_min),
        "trade_time_max": _iso(trade_max),
        "n_snapshots": len(snapshot_rows),
        "n_unique_snapshot_assets": len(snapshot_assets),
        "snapshot_assets": _truncate_list(snapshot_assets, list_limit),
        "snapshot_assets_truncated": len(snapshot_assets) > list_limit,
        "snapshot_time_min": _iso(snapshot_min),
        "snapshot_time_max": _iso(snapshot_max),
        "asset_intersection_count": len(asset_intersection),
        "asset_intersection": _truncate_list(asset_intersection, list_limit),
        "asset_intersection_truncated": len(asset_intersection) > list_limit,
        "missing_trade_assets_count": len(missing_trade_assets),
        "missing_trade_assets": _truncate_list(missing_trade_assets, list_limit),
        "missing_trade_assets_truncated": len(missing_trade_assets) > list_limit,
        "condition_id": condition,
        "snapshots_for_condition_count": len(snapshot_rows_for_condition) if condition else None,
        "snapshot_assets_for_condition": _truncate_list(snapshot_assets_for_condition, list_limit),
        "snapshot_assets_for_condition_truncated": len(snapshot_assets_for_condition) > list_limit,
        "snapshot_condition_time_min": _iso(min(condition_snapshot_times) if condition_snapshot_times else None),
        "snapshot_condition_time_max": _iso(max(condition_snapshot_times) if condition_snapshot_times else None),
        "timestamp_overlap": windows_overlap,
        "trade_window_vs_snapshot_window": overlap_detail,
        "relevant_snapshots_in_trade_window_count": len(relevant_overlap_snapshots),
        "relevant_snapshots_with_bbo_count": relevant_bbo_count,
        "relevant_snapshots_missing_bbo_count": relevant_missing_bbo_count,
        "required_assets_count": required_coverage["required_assets_count"],
        "assets_with_snapshot_coverage": required_coverage["assets_with_snapshot_coverage"],
        "assets_missing_snapshot_coverage": required_coverage["assets_missing_snapshot_coverage"],
        "assets_with_time_overlap": required_coverage["assets_with_time_overlap"],
        "assets_missing_time_overlap": required_coverage["assets_missing_time_overlap"],
        "coverage_by_asset": required_coverage["coverage_by_asset"],
        "required_time_window_by_asset": required_coverage["required_time_window_by_asset"],
        "local_available_window_by_asset": required_coverage["local_available_window_by_asset"],
        "recommended_next_action": required_coverage["recommended_next_action"],
        "likely_failure_reason": likely_failure_reason,
    }
    return diagnostics


def write_snapshot_coverage_diagnostics(
    trades: Any,
    snapshots: Any,
    output_dir: str | Path,
    *,
    condition_id: str | None = None,
    price_metadata: dict[str, Any] | None = None,
    list_limit: int = DEFAULT_LIST_LIMIT,
) -> dict[str, Any]:
    """Write snapshot coverage diagnostics JSON, CSV, and Markdown artifacts."""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    diagnostics = diagnose_snapshot_coverage(trades, snapshots, condition_id=condition_id, list_limit=list_limit)
    if price_metadata:
        diagnostics["price_source"] = price_metadata.get("price_source", "")
        diagnostics["files_considered"] = price_metadata.get("files_considered", 0)
        diagnostics["files_loaded_count"] = len(price_metadata.get("files_loaded", []) or [])
        diagnostics["compatible_snapshots"] = price_metadata.get("compatible_snapshots", diagnostics["n_snapshots"])
        diagnostics["network_used"] = bool(price_metadata.get("network_used", False))

    json_path = output_path / "smart_wallet_snapshot_coverage.json"
    csv_path = output_path / "smart_wallet_snapshot_coverage.csv"
    report_path = output_path / "smart_wallet_snapshot_coverage_report.md"
    assets_path = output_path / "smart_wallet_required_snapshot_assets.csv"
    windows_path = output_path / "smart_wallet_required_snapshot_windows.csv"
    manifest_path = output_path / "smart_wallet_snapshot_manifest.json"
    json_path.write_text(json.dumps(diagnostics, indent=2, sort_keys=True), encoding="utf-8")
    _write_coverage_csv(csv_path, diagnostics)
    report_path.write_text(_render_coverage_markdown(diagnostics), encoding="utf-8")
    _write_required_assets_csv(assets_path, diagnostics)
    _write_required_windows_csv(windows_path, diagnostics)
    manifest_path.write_text(json.dumps(_snapshot_manifest_payload(diagnostics), indent=2, sort_keys=True), encoding="utf-8")
    return {
        "diagnostics": diagnostics,
        "paths": {
            "snapshot_coverage_json": json_path,
            "snapshot_coverage_csv": csv_path,
            "snapshot_coverage_report_md": report_path,
            "required_snapshot_assets_csv": assets_path,
            "required_snapshot_windows_csv": windows_path,
            "snapshot_manifest_json": manifest_path,
        },
    }


def _required_coverage_by_asset(manifest: Any, snapshot_rows: list[dict[str, Any]]) -> dict[str, Any]:
    manifest_rows = manifest.to_dict("records") if hasattr(manifest, "to_dict") else []
    snapshot_windows = _snapshot_windows_by_asset(snapshot_rows)
    coverage_rows: list[dict[str, Any]] = []
    required_windows: dict[str, dict[str, str]] = {}
    local_windows: dict[str, dict[str, str]] = {}
    assets_with_snapshot_coverage: list[str] = []
    assets_missing_snapshot_coverage: list[str] = []
    assets_with_time_overlap: list[str] = []
    assets_missing_time_overlap: list[str] = []
    for row in manifest_rows:
        asset = str(row.get("asset", "")).strip()
        if not asset:
            continue
        required_start = _parse_timestamp(row.get("required_start_ts"))
        required_end = _parse_timestamp(row.get("required_end_ts"))
        local_start, local_end = snapshot_windows.get(asset, (None, None))
        has_snapshot = local_start is not None and local_end is not None
        has_overlap = _windows_overlap(required_start, required_end, local_start, local_end)
        required_windows[asset] = {
            "required_start_ts": _iso(required_start),
            "required_end_ts": _iso(required_end),
        }
        if has_snapshot:
            local_windows[asset] = {"local_start_ts": _iso(local_start), "local_end_ts": _iso(local_end)}
            assets_with_snapshot_coverage.append(asset)
        else:
            assets_missing_snapshot_coverage.append(asset)
        if has_overlap:
            assets_with_time_overlap.append(asset)
        else:
            assets_missing_time_overlap.append(asset)
        coverage_rows.append(
            {
                "condition_id": row.get("condition_id", ""),
                "asset": asset,
                "outcome": row.get("outcome", ""),
                "outcome_index": row.get("outcome_index"),
                "n_trades": row.get("n_trades", 0),
                "required_start_ts": _iso(required_start),
                "required_end_ts": _iso(required_end),
                "local_start_ts": _iso(local_start),
                "local_end_ts": _iso(local_end),
                "has_snapshot_coverage": has_snapshot,
                "has_time_overlap": has_overlap,
                "total_trade_size": row.get("total_trade_size", 0.0),
                "gross_volume": row.get("gross_volume", 0.0),
            }
        )
    if not manifest_rows:
        action = NO_TRADES_AVAILABLE
    elif assets_missing_snapshot_coverage:
        action = COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS
    elif assets_missing_time_overlap:
        action = EXTEND_COLLECTION_WINDOW
    else:
        action = READY_FOR_MARKOUTS
    return {
        "required_assets_count": len([row for row in manifest_rows if str(row.get("asset", "")).strip()]),
        "assets_with_snapshot_coverage": sorted(assets_with_snapshot_coverage),
        "assets_missing_snapshot_coverage": sorted(assets_missing_snapshot_coverage),
        "assets_with_time_overlap": sorted(assets_with_time_overlap),
        "assets_missing_time_overlap": sorted(assets_missing_time_overlap),
        "coverage_by_asset": sorted(coverage_rows, key=lambda item: item["asset"]),
        "required_time_window_by_asset": required_windows,
        "local_available_window_by_asset": local_windows,
        "recommended_next_action": action,
    }


def _snapshot_windows_by_asset(snapshot_rows: list[dict[str, Any]]) -> dict[str, tuple[datetime | None, datetime | None]]:
    grouped: dict[str, list[datetime]] = {}
    for row in snapshot_rows:
        timestamp = _parse_timestamp(_row_value(row, "timestamp", "snapshot_timestamp", "created_at", "createdAt", "time", "ts"))
        if timestamp is None:
            continue
        for asset in _snapshot_assets([row]):
            grouped.setdefault(asset, []).append(timestamp)
    return {asset: (min(values), max(values)) for asset, values in grouped.items() if values}


def _records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if hasattr(value, "to_dict"):
        try:
            records = value.to_dict("records")
        except TypeError:
            records = value.to_dict()
        if isinstance(records, list):
            return [dict(item) for item in records if isinstance(item, dict)]
        if isinstance(records, dict):
            return [dict(records)]
    if isinstance(value, dict):
        for key in ("data", "rows", "trades", "snapshots"):
            if isinstance(value.get(key), list):
                return _records(value[key])
        return [dict(value)]
    rows: list[dict[str, Any]] = []
    try:
        iterator = iter(value)
    except TypeError:
        return []
    for item in iterator:
        if is_dataclass(item):
            rows.append(asdict(item))
        elif isinstance(item, dict):
            rows.append(dict(item))
        else:
            row = {
                key: getattr(item, key)
                for key in dir(item)
                if not key.startswith("_") and not callable(getattr(item, key, None))
            }
            if row:
                rows.append(row)
    return rows


def _row_value(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _snapshot_assets(rows: list[dict[str, Any]]) -> list[str]:
    values: set[str] = set()
    for row in rows:
        for key in ("asset_id", "assetId", "asset", "token_id", "tokenId", "token"):
            value = row.get(key)
            if value not in (None, ""):
                values.add(str(value).strip())
    return sorted(values)


def _snapshots_for_assets(rows: list[dict[str, Any]], assets: list[str]) -> list[dict[str, Any]]:
    asset_set = set(assets)
    if not asset_set:
        return []
    return [row for row in rows if asset_set.intersection(_snapshot_assets([row]))]


def _snapshots_in_window(rows: list[dict[str, Any]], start: datetime | None, end: datetime | None) -> list[dict[str, Any]]:
    if start is None or end is None:
        return rows
    result: list[dict[str, Any]] = []
    for row in rows:
        timestamp = _parse_timestamp(_row_value(row, "timestamp", "snapshot_timestamp", "created_at", "createdAt", "time", "ts"))
        if timestamp is not None and start <= timestamp <= end:
            result.append(row)
    return result


def _has_bbo(row: dict[str, Any]) -> bool:
    mid = _as_float(_row_value(row, "mid", "midpoint", "market_mid"))
    if mid is not None:
        return True
    best_bid = _as_float(_row_value(row, "best_bid", "bestBid", "bid", "highest_bid"))
    best_ask = _as_float(_row_value(row, "best_ask", "bestAsk", "ask", "lowest_ask"))
    return best_bid is not None and best_ask is not None


def _likely_failure_reason(
    *,
    snapshot_rows: list[dict[str, Any]],
    asset_intersection: list[str],
    windows_overlap: bool,
    relevant_overlap_snapshots: list[dict[str, Any]],
    relevant_bbo_count: int,
    trade_rows: list[dict[str, Any]],
) -> str:
    if not snapshot_rows:
        return NO_SNAPSHOTS_LOADED
    if trade_rows and not asset_intersection:
        return NO_ASSET_INTERSECTION
    if asset_intersection and not windows_overlap:
        return ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP
    if asset_intersection and windows_overlap and relevant_overlap_snapshots and relevant_bbo_count == 0:
        return MISSING_BBO
    if asset_intersection and windows_overlap:
        return ASSET_INTERSECTION_AND_TIME_OVERLAP
    return UNKNOWN


def _windows_overlap(
    trade_min: datetime | None,
    trade_max: datetime | None,
    snapshot_min: datetime | None,
    snapshot_max: datetime | None,
) -> bool:
    if trade_min is None or trade_max is None or snapshot_min is None or snapshot_max is None:
        return False
    return trade_min <= snapshot_max and snapshot_min <= trade_max


def _overlap_detail(
    trade_min: datetime | None,
    trade_max: datetime | None,
    snapshot_min: datetime | None,
    snapshot_max: datetime | None,
) -> str:
    if trade_min is None or trade_max is None:
        return "NO_TRADE_TIME_WINDOW"
    if snapshot_min is None or snapshot_max is None:
        return "NO_SNAPSHOT_TIME_WINDOW"
    if not _windows_overlap(trade_min, trade_max, snapshot_min, snapshot_max):
        return "NO_OVERLAP"
    if snapshot_min <= trade_min and snapshot_max >= trade_max:
        return "FULL_TRADE_WINDOW_COVERED_BY_SNAPSHOTS"
    return "PARTIAL_OVERLAP"


def _parse_timestamp(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        numeric = float(text)
        while numeric > 10_000_000_000:
            numeric = numeric / 1000
        return datetime.fromtimestamp(numeric, tz=timezone.utc)
    except (OSError, OverflowError, TypeError, ValueError):
        pass
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _as_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _sorted_unique(values: Any) -> list[str]:
    return sorted({str(value).strip() for value in values if value not in (None, "") and str(value).strip()})


def _truncate_list(values: list[str], limit: int) -> list[str]:
    return values[: max(0, limit)]


def _iso(value: datetime | None) -> str:
    return value.astimezone(timezone.utc).isoformat() if value else ""


def _write_coverage_csv(path: Path, diagnostics: dict[str, Any]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(diagnostics.keys()))
        writer.writeheader()
        writer.writerow({key: _csv_value(value) for key, value in diagnostics.items()})


def _csv_value(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True)
    return value


def _write_required_assets_csv(path: Path, diagnostics: dict[str, Any]) -> None:
    rows = diagnostics.get("coverage_by_asset", []) or []
    fieldnames = ["condition_id", "asset", "outcome", "outcome_index", "n_trades", "total_trade_size", "gross_volume"]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def _write_required_windows_csv(path: Path, diagnostics: dict[str, Any]) -> None:
    rows = diagnostics.get("coverage_by_asset", []) or []
    fieldnames = [
        "condition_id",
        "asset",
        "outcome",
        "outcome_index",
        "n_trades",
        "required_start_ts",
        "required_end_ts",
        "local_start_ts",
        "local_end_ts",
        "has_snapshot_coverage",
        "has_time_overlap",
        "total_trade_size",
        "gross_volume",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def _snapshot_manifest_payload(diagnostics: dict[str, Any]) -> dict[str, Any]:
    rows = diagnostics.get("coverage_by_asset", []) or []
    starts = [row.get("required_start_ts", "") for row in rows if row.get("required_start_ts")]
    ends = [row.get("required_end_ts", "") for row in rows if row.get("required_end_ts")]
    return {
        "required_assets_count": diagnostics.get("required_assets_count", 0),
        "required_window_start": min(starts) if starts else "",
        "required_window_end": max(ends) if ends else "",
        "required_assets": [row.get("asset", "") for row in rows if row.get("asset")],
        "required_windows": rows,
        "coverage_by_asset": diagnostics.get("coverage_by_asset", []),
        "recommended_next_action": diagnostics.get("recommended_next_action", ""),
        "network_used": False,
    }


def _render_coverage_markdown(diagnostics: dict[str, Any]) -> str:
    reason = diagnostics.get("likely_failure_reason", UNKNOWN)
    lines = [
        "# Smart wallet snapshot coverage diagnostics",
        "",
        "Local/offline diagnostic for whether collected trades can be matched to local price snapshots.",
        "",
        "## Summary",
        f"- trades: `{diagnostics.get('n_trades', 0)}`",
        f"- unique trade assets: `{diagnostics.get('n_unique_trade_assets', 0)}`",
        f"- snapshots: `{diagnostics.get('n_snapshots', 0)}`",
        f"- unique snapshot assets: `{diagnostics.get('n_unique_snapshot_assets', 0)}`",
        f"- asset intersection: `{diagnostics.get('asset_intersection_count', 0)}`",
        f"- trade window: `{diagnostics.get('trade_time_min', '')}` → `{diagnostics.get('trade_time_max', '')}`",
        f"- snapshot window: `{diagnostics.get('snapshot_time_min', '')}` → `{diagnostics.get('snapshot_time_max', '')}`",
        f"- timestamp overlap: `{diagnostics.get('timestamp_overlap', False)}` ({diagnostics.get('trade_window_vs_snapshot_window', '')})",
        f"- likely failure reason: `{reason}`",
        f"- required_assets_count: `{diagnostics.get('required_assets_count', 0)}`",
        f"- assets_with_snapshot_coverage: `{len(diagnostics.get('assets_with_snapshot_coverage', []) or [])}`",
        f"- assets_missing_snapshot_coverage: `{len(diagnostics.get('assets_missing_snapshot_coverage', []) or [])}`",
        f"- assets_with_time_overlap: `{len(diagnostics.get('assets_with_time_overlap', []) or [])}`",
        f"- assets_missing_time_overlap: `{len(diagnostics.get('assets_missing_time_overlap', []) or [])}`",
        f"- recommended_next_action: `{diagnostics.get('recommended_next_action', '')}`",
        "",
        "## Plain-language explanation",
        _failure_explanation(diagnostics),
        "",
        "## Assets",
        f"- trade_assets: `{diagnostics.get('trade_assets', [])}`",
        f"- snapshot_assets: `{diagnostics.get('snapshot_assets', [])}`",
        f"- asset_intersection: `{diagnostics.get('asset_intersection', [])}`",
        f"- missing_trade_assets: `{diagnostics.get('missing_trade_assets', [])}`",
        "",
        "## Required forward markout windows",
        f"- required_time_window_by_asset: `{diagnostics.get('required_time_window_by_asset', {})}`",
        f"- local_available_window_by_asset: `{diagnostics.get('local_available_window_by_asset', {})}`",
        "",
        "## Condition coverage",
        f"- condition_id: `{diagnostics.get('condition_id', '')}`",
        f"- snapshots_for_condition_count: `{diagnostics.get('snapshots_for_condition_count', None)}`",
        f"- snapshot_assets_for_condition: `{diagnostics.get('snapshot_assets_for_condition', [])}`",
        f"- snapshot_condition_window: `{diagnostics.get('snapshot_condition_time_min', '')}` → `{diagnostics.get('snapshot_condition_time_max', '')}`",
        "",
        "Safety: local/offline diagnostics only; no auth, no wallet/private keys/signing, no order posting/cancelation, no broker, no execution, no paper/live trading.",
    ]
    return "\n".join(lines) + "\n"


def _failure_explanation(diagnostics: dict[str, Any]) -> str:
    reason = diagnostics.get("likely_failure_reason")
    if reason == NO_SNAPSHOTS_LOADED:
        return "No local snapshots were loaded, so markouts cannot be evaluated."
    if reason == NO_ASSET_INTERSECTION:
        return "Local snapshots were loaded, but none use the same asset/token IDs as the trades. Markouts stay missing because the matcher keys by asset/token."
    if reason == ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP:
        return "Some local snapshots share trade asset/token IDs, but their time window does not overlap the trade window."
    if reason == MISSING_BBO:
        return "Matching local snapshots exist in the trade window, but they lack enough best bid/ask or mid data to compute markouts."
    if reason == ASSET_INTERSECTION_AND_TIME_OVERLAP:
        return "Local snapshots share trade asset/token IDs and overlap in time; markout evaluation should be possible unless later horizon/lag constraints filter matches."
    return "Coverage is inconclusive from the available local artifacts."


__all__ = [
    "ASSET_INTERSECTION_AND_TIME_OVERLAP",
    "ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP",
    "MISSING_BBO",
    "NO_ASSET_INTERSECTION",
    "NO_SNAPSHOTS_LOADED",
    "READY_FOR_MARKOUTS",
    "COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS",
    "EXTEND_COLLECTION_WINDOW",
    "NO_TRADES_AVAILABLE",
    "UNKNOWN",
    "diagnose_snapshot_coverage",
    "write_snapshot_coverage_diagnostics",
]
