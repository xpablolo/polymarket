"""Required snapshot coverage manifests for smart-wallet forward markout research.

All functions are local/report-only. They do not call external APIs, do not collect
snapshots, and do not interact with wallets, orders, execution, or paper trading.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from pm_sports.research.smart_wallets.schemas import WalletTrade

DEFAULT_PLAN_INTERVAL_SECONDS = 5
DEFAULT_POST_BUFFER_SECONDS = 120


def build_required_snapshot_manifest(
    trades: list[WalletTrade] | pd.DataFrame,
    horizons_seconds: list[int],
    pre_buffer_seconds: int = 0,
    post_buffer_seconds: int = DEFAULT_POST_BUFFER_SECONDS,
) -> pd.DataFrame:
    """Build one required snapshot window per unique trade asset.

    Asset/token identifiers are kept as strings end-to-end. They are never cast
    through floats because Polymarket token IDs can exceed safe numeric ranges.
    """
    rows = _trade_records(trades)
    horizons = _normalize_horizons(horizons_seconds)
    min_horizon = min(horizons)
    max_horizon = max(horizons)
    normalized: list[dict[str, Any]] = []
    for row in rows:
        asset = _as_str(_first(row, "asset", "asset_id", "assetId", "token_id", "tokenId", "token"))
        ts = _parse_timestamp(_first(row, "timestamp", "trade_timestamp", "created_at", "createdAt", "time", "ts"))
        if not asset or ts is None:
            continue
        price = _as_float(_first(row, "price", "trade_price"))
        size = _as_float(_first(row, "size", "trade_size", "shares", "quantity"))
        normalized.append(
            {
                "condition_id": _as_str(_first(row, "condition_id", "conditionId", "market", "marketId")),
                "asset": asset,
                "outcome": _as_str(_first(row, "outcome", "outcomeName")),
                "outcome_index": _as_optional_int(_first(row, "outcome_index", "outcomeIndex", "outcome_idx")),
                "timestamp": ts,
                "size": size,
                "price": price,
            }
        )

    if not normalized:
        return pd.DataFrame(columns=_manifest_columns())

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in normalized:
        grouped.setdefault(row["asset"], []).append(row)

    manifest_rows: list[dict[str, Any]] = []
    for asset, asset_rows in sorted(grouped.items(), key=lambda item: item[0]):
        ordered = sorted(asset_rows, key=lambda item: item["timestamp"])
        first_ts = ordered[0]["timestamp"]
        last_ts = ordered[-1]["timestamp"]
        total_size = sum((row.get("size") or 0.0) for row in ordered)
        gross_volume = sum((row.get("price") or 0.0) * (row.get("size") or 0.0) for row in ordered)
        manifest_rows.append(
            {
                "condition_id": _first_non_empty(row.get("condition_id") for row in ordered),
                "asset": str(asset),
                "outcome": _first_non_empty(row.get("outcome") for row in ordered),
                "outcome_index": _first_non_none(row.get("outcome_index") for row in ordered),
                "n_trades": len(ordered),
                "first_trade_ts": _iso(first_ts),
                "last_trade_ts": _iso(last_ts),
                "required_start_ts": _iso(first_ts + timedelta(seconds=min_horizon - int(pre_buffer_seconds))),
                "required_end_ts": _iso(last_ts + timedelta(seconds=max_horizon + int(post_buffer_seconds))),
                "horizons_seconds": ",".join(str(item) for item in horizons),
                "total_trade_size": total_size,
                "gross_volume": gross_volume,
            }
        )
    return pd.DataFrame(manifest_rows, columns=_manifest_columns())


def write_snapshot_manifest_bundle(
    trades: list[WalletTrade] | pd.DataFrame,
    output_dir: str | Path,
    *,
    horizons_seconds: Iterable[int],
    pre_buffer_seconds: int = 0,
    post_buffer_seconds: int = DEFAULT_POST_BUFFER_SECONDS,
) -> dict[str, Any]:
    """Write required asset/window CSV, manifest JSON, and Markdown report."""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    horizons = _normalize_horizons(horizons_seconds)
    manifest = build_required_snapshot_manifest(
        trades,
        horizons,
        pre_buffer_seconds=pre_buffer_seconds,
        post_buffer_seconds=post_buffer_seconds,
    )
    assets = manifest[["condition_id", "asset", "outcome", "outcome_index", "n_trades", "total_trade_size", "gross_volume"]].copy() if not manifest.empty else pd.DataFrame(columns=["condition_id", "asset", "outcome", "outcome_index", "n_trades", "total_trade_size", "gross_volume"])
    windows = manifest.copy()
    assets_path = output_path / "smart_wallet_required_snapshot_assets.csv"
    windows_path = output_path / "smart_wallet_required_snapshot_windows.csv"
    json_path = output_path / "smart_wallet_snapshot_manifest.json"
    report_path = output_path / "smart_wallet_snapshot_manifest_report.md"
    assets.to_csv(assets_path, index=False)
    windows.to_csv(windows_path, index=False)
    payload = _manifest_payload(manifest, horizons, pre_buffer_seconds, post_buffer_seconds)
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    report_path.write_text(render_snapshot_manifest_markdown(payload), encoding="utf-8")
    return {
        "manifest": manifest,
        "payload": payload,
        "paths": {
            "required_snapshot_assets_csv": assets_path,
            "required_snapshot_windows_csv": windows_path,
            "snapshot_manifest_json": json_path,
            "snapshot_manifest_report_md": report_path,
        },
    }


def write_snapshot_collection_plan(
    manifest: pd.DataFrame,
    output_dir: str | Path,
    *,
    horizons_seconds: Iterable[int],
    polling_interval_seconds: int = DEFAULT_PLAN_INTERVAL_SECONDS,
) -> Path:
    """Write a report-only targeted collection plan. It does not collect."""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    horizons = _normalize_horizons(horizons_seconds)
    path = output_path / "smart_wallet_snapshot_collection_plan.md"
    path.write_text(_render_collection_plan(manifest, horizons, polling_interval_seconds), encoding="utf-8")
    return path


def render_snapshot_manifest_markdown(payload: dict[str, Any]) -> str:
    rows = payload.get("required_windows", []) or []
    lines = [
        "# Smart wallet required snapshot manifest",
        "",
        "Local/report-only manifest for forward markout readiness. No external APIs are called.",
        "",
        "## Summary",
        f"- required_assets_count: `{payload.get('required_assets_count', 0)}`",
        f"- required_window_start: `{payload.get('required_window_start', '')}`",
        f"- required_window_end: `{payload.get('required_window_end', '')}`",
        f"- horizons_seconds: `{payload.get('horizons_seconds', [])}`",
        "",
        "## Required windows by asset",
    ]
    if not rows:
        lines.append("- No trades available; no required snapshot assets.")
    else:
        for row in rows:
            lines.append(
                f"- condition_id=`{row.get('condition_id', '')}` asset=`{row.get('asset', '')}` outcome=`{row.get('outcome', '')}` "
                f"trades=`{row.get('n_trades', 0)}` required=`{row.get('required_start_ts', '')}` → `{row.get('required_end_ts', '')}`"
            )
    lines.extend(
        [
            "",
            "Safety: manifest/report-only; no auth, no wallets/private keys/signing, no order posting/cancelation, no broker, no execution, no paper/live trading.",
        ]
    )
    return "\n".join(lines) + "\n"


def _render_collection_plan(manifest: pd.DataFrame, horizons: list[int], polling_interval_seconds: int) -> str:
    rows = manifest.to_dict("records") if hasattr(manifest, "to_dict") else []
    lines = [
        "# Smart wallet targeted snapshot collection plan",
        "",
        "Report-only plan. This command does NOT collect snapshots and does NOT call external APIs.",
        "",
        "## Critical warnings",
        "- Historical markouts cannot be reconstructed unless matching BBO snapshots were already collected for the required asset IDs and times.",
        "- New forward collection only supports future trades after collection starts; it cannot validate trades that already happened without prior snapshots.",
        "- Research-only: no auth, private keys, signing, orders, cancelations, broker, execution, paper/live trading, or copy-trading.",
        "",
        "## Suggested parameters",
        f"- horizons_seconds: `{horizons}`",
        f"- suggested polling/websocket interval: `{polling_interval_seconds}s`",
        "- suggested collection duration: from before the expected first future trade through max(horizon) plus buffer after the last future trade.",
        "",
        "## Required assets",
    ]
    if not rows:
        lines.append("- No trades available; no collection targets.")
    else:
        for row in rows:
            lines.append(
                f"- condition_id=`{row.get('condition_id', '')}` asset_ids=`{row.get('asset', '')}` "
                f"outcome=`{row.get('outcome', '')}` required_window=`{row.get('required_start_ts', '')}` → `{row.get('required_end_ts', '')}`"
            )
    return "\n".join(lines) + "\n"


def _manifest_payload(manifest: pd.DataFrame, horizons: list[int], pre_buffer_seconds: int, post_buffer_seconds: int) -> dict[str, Any]:
    rows = manifest.to_dict("records") if not manifest.empty else []
    starts = [row.get("required_start_ts", "") for row in rows if row.get("required_start_ts")]
    ends = [row.get("required_end_ts", "") for row in rows if row.get("required_end_ts")]
    return {
        "required_assets_count": len(rows),
        "required_window_start": min(starts) if starts else "",
        "required_window_end": max(ends) if ends else "",
        "horizons_seconds": horizons,
        "pre_buffer_seconds": int(pre_buffer_seconds),
        "post_buffer_seconds": int(post_buffer_seconds),
        "required_assets": [str(row.get("asset", "")) for row in rows if row.get("asset")],
        "required_windows": rows,
        "network_used": False,
    }


def _trade_records(value: Any) -> list[dict[str, Any]]:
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
    return rows


def _manifest_columns() -> list[str]:
    return [
        "condition_id",
        "asset",
        "outcome",
        "outcome_index",
        "n_trades",
        "first_trade_ts",
        "last_trade_ts",
        "required_start_ts",
        "required_end_ts",
        "horizons_seconds",
        "total_trade_size",
        "gross_volume",
    ]


def _normalize_horizons(horizons_seconds: Iterable[int]) -> list[int]:
    values: list[int] = []
    for item in horizons_seconds:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in values:
            values.append(value)
    return sorted(values) or [60, 300, 900, 3600]


def _first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return ""


def _first_non_empty(values: Iterable[Any]) -> str:
    for value in values:
        text = _as_str(value)
        if text:
            return text
    return ""


def _first_non_none(values: Iterable[Any]) -> int | None:
    for value in values:
        if value is not None:
            return value
    return None


def _as_str(value: Any) -> str:
    if value in (None, ""):
        return ""
    return str(value).strip()


def _as_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_optional_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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


def _iso(value: datetime | None) -> str:
    return value.astimezone(timezone.utc).isoformat() if value else ""


__all__ = [
    "build_required_snapshot_manifest",
    "render_snapshot_manifest_markdown",
    "write_snapshot_collection_plan",
    "write_snapshot_manifest_bundle",
]
