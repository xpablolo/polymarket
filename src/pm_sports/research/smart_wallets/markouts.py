"""Ex-post markout analysis for smart-wallet research flows.

This module is deliberately local/offline: it compares public historical trade
rows against local price snapshots. It does not call live APIs or integrate with
wallets, orders, execution, paper trading, brokers, or copy-trading.
"""

from __future__ import annotations

import csv
from bisect import bisect_left
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from pm_sports.research.smart_wallets.diagnostics import write_snapshot_coverage_diagnostics
from pm_sports.research.smart_wallets.price_sources import load_price_snapshots
from pm_sports.research.smart_wallets.reports import enrich_profiles_with_markouts, write_smart_wallet_markout_report
from pm_sports.research.smart_wallets.schemas import (
    PriceSnapshot,
    TradeMarkout,
    WalletMarkoutSummary,
    WalletTrade,
    wallet_trade_from_raw,
)

OK = "OK"
NO_SNAPSHOT_FOR_ASSET = "NO_SNAPSHOT_FOR_ASSET"
NO_FUTURE_SNAPSHOT = "NO_FUTURE_SNAPSHOT"
SNAPSHOT_TOO_FAR = "SNAPSHOT_TOO_FAR"
MISSING_BBO = "MISSING_BBO"
BAD_TRADE_PRICE = "BAD_TRADE_PRICE"
BAD_SIDE = "BAD_SIDE"
BAD_TRADE_TIMESTAMP = "BAD_TRADE_TIMESTAMP"
DEFAULT_HORIZONS_SECONDS = (60, 300, 900, 3600)


def compute_trade_markouts(
    trades: Iterable[WalletTrade],
    price_snapshots: Iterable[PriceSnapshot],
    horizons_seconds: Iterable[int] = DEFAULT_HORIZONS_SECONDS,
    max_snapshot_lag_seconds: int | float = 120,
) -> list[TradeMarkout]:
    """Compute bounded future-mid markouts for each trade/horizon.

    Matching is asset/token-id exact and only considers snapshots at or after the
    target timestamp. Older snapshots are never used for future markouts.
    """
    horizons = _normalize_horizons(horizons_seconds)
    snapshot_index = _snapshot_index(price_snapshots)
    rows: list[TradeMarkout] = []
    for trade in trades:
        trade_ts = _parse_timestamp(trade.timestamp)
        side = (trade.side or "").upper()
        asset = trade.asset or ""
        for horizon in horizons:
            target_ts = trade_ts + timedelta(seconds=horizon) if trade_ts else None
            row = _base_markout_row(trade, horizon, target_ts)
            if side not in {"BUY", "SELL"}:
                row.match_status = BAD_SIDE
                row.warning = BAD_SIDE
                rows.append(row)
                continue
            if trade.price <= 0:
                row.match_status = BAD_TRADE_PRICE
                row.warning = BAD_TRADE_PRICE
                rows.append(row)
                continue
            if trade_ts is None or target_ts is None:
                row.match_status = NO_FUTURE_SNAPSHOT
                row.warning = BAD_TRADE_TIMESTAMP
                rows.append(row)
                continue
            if not asset or asset not in snapshot_index:
                row.match_status = NO_SNAPSHOT_FOR_ASSET
                rows.append(row)
                continue
            timestamps, snapshots = snapshot_index[asset]
            idx = bisect_left(timestamps, target_ts.timestamp())
            if idx >= len(snapshots):
                row.match_status = NO_FUTURE_SNAPSHOT
                rows.append(row)
                continue
            snapshot = snapshots[idx]
            snapshot_ts = _parse_timestamp(snapshot.timestamp)
            if snapshot_ts is None:
                row.match_status = NO_FUTURE_SNAPSHOT
                row.warning = "BAD_SNAPSHOT_TIMESTAMP"
                rows.append(row)
                continue
            latency = (snapshot_ts - target_ts).total_seconds()
            row.matched_snapshot_timestamp = snapshot.timestamp
            row.match_latency_seconds = latency
            row.future_mid = snapshot.mid
            row.future_best_bid = snapshot.best_bid
            row.future_best_ask = snapshot.best_ask
            row.future_spread = snapshot.spread
            row.source = snapshot.source
            if latency > float(max_snapshot_lag_seconds):
                row.match_status = SNAPSHOT_TOO_FAR
                rows.append(row)
                continue
            if snapshot.mid is None or snapshot.best_bid is None or snapshot.best_ask is None:
                row.match_status = MISSING_BBO
                rows.append(row)
                continue
            signed = snapshot.mid - trade.price if side == "BUY" else trade.price - snapshot.mid
            row.signed_markout = signed
            row.signed_markout_bps_or_pp = signed * 10_000.0
            row.notional_markout = signed * trade.size
            row.match_status = OK
            rows.append(row)
    return rows


def summarize_wallet_markouts(markouts: Iterable[TradeMarkout]) -> list[WalletMarkoutSummary]:
    """Aggregate trade markouts into transparent wallet-level summaries."""
    groups: dict[tuple[str, str], list[TradeMarkout]] = defaultdict(list)
    for row in markouts:
        groups[(row.proxy_wallet, row.condition_id)].append(row)
    summaries = [_summary_for_group(proxy_wallet, condition_id, rows) for (proxy_wallet, condition_id), rows in groups.items()]
    return sorted(summaries, key=lambda row: row.markout_score, reverse=True)


summary_wallet_markouts = summarize_wallet_markouts


def load_wallet_trades_csv(path: str | Path) -> list[WalletTrade]:
    csv_path = Path(path)
    if not csv_path.exists():
        return []
    with csv_path.open(newline="", encoding="utf-8") as handle:
        return [wallet_trade_from_raw(row) for row in csv.DictReader(handle)]


def run_smart_wallet_markout_analysis(
    *,
    input_dir: str | Path,
    condition_id: str,
    price_source: str | Path = "auto",
    horizons_seconds: Iterable[int] = DEFAULT_HORIZONS_SECONDS,
    max_snapshot_lag_seconds: int | float = 120,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run local markout analysis from ``smart_wallet_trades.csv`` and snapshots."""
    input_path = Path(input_dir)
    output_path = Path(output_dir) if output_dir is not None else input_path
    trades = load_wallet_trades_csv(input_path / "smart_wallet_trades.csv")
    snapshots, price_meta = load_price_snapshots(
        price_source,
        condition_id=condition_id,
        search_roots=[input_path, Path("data")],
    )
    coverage_result = write_snapshot_coverage_diagnostics(
        trades,
        snapshots,
        output_path,
        condition_id=condition_id,
        price_metadata=price_meta,
    )
    horizons = _normalize_horizons(horizons_seconds)
    if snapshots:
        markouts = compute_trade_markouts(trades, snapshots, horizons_seconds=horizons, max_snapshot_lag_seconds=max_snapshot_lag_seconds)
        summaries = summarize_wallet_markouts(markouts)
    else:
        markouts = []
        summaries = []
    report_path = write_smart_wallet_markout_report(
        condition_id,
        trades,
        markouts,
        summaries,
        output_path,
        input_dir=input_path,
        price_source=price_source,
        horizons_seconds=horizons,
        max_snapshot_lag_seconds=max_snapshot_lag_seconds,
        price_metadata=price_meta,
    )
    enriched_profiles = enrich_profiles_with_markouts(input_path, summaries)
    return {
        "condition_id": condition_id,
        "input_dir": input_path,
        "output_dir": output_path,
        "trades_count": len(trades),
        "snapshots_count": len(snapshots),
        "markouts_count": len(markouts),
        "ok_markouts_count": sum(1 for row in markouts if row.match_status == OK),
        "summaries_count": len(summaries),
        "price_metadata": price_meta,
        "snapshot_coverage": coverage_result["diagnostics"],
        "paths": {
            "trade_markouts_csv": output_path / "smart_wallet_trade_markouts.csv",
            "markout_summary_csv": output_path / "smart_wallet_markout_summary.csv",
            "markout_report_md": report_path,
            "enriched_profiles_csv": enriched_profiles,
            **coverage_result["paths"],
        },
    }


def _snapshot_index(price_snapshots: Iterable[PriceSnapshot]) -> dict[str, tuple[list[float], list[PriceSnapshot]]]:
    grouped: dict[str, list[tuple[float, PriceSnapshot]]] = defaultdict(list)
    for snapshot in price_snapshots:
        snapshot_ts = _parse_timestamp(snapshot.timestamp)
        if snapshot_ts is None:
            continue
        keys = {snapshot.asset_id, snapshot.token_id}
        for key in keys:
            if key:
                grouped[key].append((snapshot_ts.timestamp(), snapshot))
    index: dict[str, tuple[list[float], list[PriceSnapshot]]] = {}
    for key, values in grouped.items():
        ordered = sorted(values, key=lambda item: item[0])
        index[key] = ([item[0] for item in ordered], [item[1] for item in ordered])
    return index


def _base_markout_row(trade: WalletTrade, horizon: int, target_ts: datetime | None) -> TradeMarkout:
    return TradeMarkout(
        proxy_wallet=trade.proxy_wallet,
        condition_id=trade.condition_id,
        asset=trade.asset,
        side=(trade.side or "").upper(),
        outcome=trade.outcome,
        outcome_index=trade.outcome_index,
        trade_timestamp=trade.timestamp,
        trade_price=trade.price,
        trade_size=trade.size,
        horizon_seconds=int(horizon),
        target_timestamp=_iso(target_ts),
    )


def _summary_for_group(proxy_wallet: str, condition_id: str, rows: list[TradeMarkout]) -> WalletMarkoutSummary:
    trade_rows: dict[tuple[Any, ...], TradeMarkout] = {}
    for row in rows:
        trade_rows.setdefault(_markout_trade_key(row), row)
    n_trades = len(trade_rows)
    gross_volume = sum(row.trade_price * row.trade_size for row in trade_rows.values())
    by_horizon: dict[int, list[TradeMarkout]] = defaultdict(list)
    for row in rows:
        by_horizon[int(row.horizon_seconds)].append(row)
    ok_by_horizon = {horizon: [row for row in horizon_rows if row.match_status == OK and row.signed_markout is not None] for horizon, horizon_rows in by_horizon.items()}
    ok_300 = ok_by_horizon.get(300, [])
    rows_300 = by_horizon.get(300, [])
    n_marked_300 = len(ok_300)
    n_missing_300 = max(0, len(rows_300) - n_marked_300) if rows_300 else sum(1 for row in rows if row.match_status != OK)
    hit_rate_300 = _hit_rate(ok_300)
    vw_300 = _volume_weighted_markout(ok_300)
    notional_300 = _sum_notional(ok_300)
    missing_rate = (n_missing_300 / len(rows_300)) if rows_300 else (1.0 if rows else 0.0)
    low_sample_penalty = max(0, 5 - n_marked_300) * 2.0
    missing_data_penalty = missing_rate * 10.0
    score = 100.0 * (vw_300 or 0.0) + 25.0 * ((hit_rate_300 if hit_rate_300 is not None else 0.5) - 0.5) - low_sample_penalty - missing_data_penalty
    warnings = _summary_warnings(rows=list(trade_rows.values()), n_marked_300=n_marked_300, missing_rate=missing_rate, vw_300=vw_300, hit_rate_300=hit_rate_300)
    return WalletMarkoutSummary(
        proxy_wallet=proxy_wallet,
        condition_id=condition_id,
        n_trades=n_trades,
        n_marked_trades=n_marked_300,
        n_missing_markouts=n_missing_300,
        gross_volume=gross_volume,
        avg_signed_markout_60s=_avg_signed(ok_by_horizon.get(60, [])),
        avg_signed_markout_300s=_avg_signed(ok_300),
        avg_signed_markout_900s=_avg_signed(ok_by_horizon.get(900, [])),
        avg_signed_markout_3600s=_avg_signed(ok_by_horizon.get(3600, [])),
        median_signed_markout_300s=_median_signed(ok_300),
        hit_rate_300s=hit_rate_300,
        volume_weighted_markout_300s=vw_300,
        notional_markout_300s=notional_300,
        markout_score=score,
        warnings=";".join(warnings),
    )


def _summary_warnings(*, rows: list[TradeMarkout], n_marked_300: int, missing_rate: float, vw_300: float | None, hit_rate_300: float | None) -> list[str]:
    warnings: list[str] = []
    if n_marked_300 < 5:
        warnings.append("LOW_MARKOUT_SAMPLE")
    if missing_rate > 0.5:
        warnings.append("HIGH_MISSING_MARKOUTS")
    if vw_300 is not None and vw_300 < 0:
        warnings.append("NEGATIVE_MARKOUT")
    if n_marked_300 >= 3 and (vw_300 or 0.0) > 0 and (hit_rate_300 or 0.0) > 0.5:
        warnings.append("POSITIVE_MARKOUT_CANDIDATE")
    sides = [row.side for row in rows if row.side in {"BUY", "SELL"}]
    if len(sides) >= 4:
        buy_share = sides.count("BUY") / len(sides)
        if 0.35 <= buy_share <= 0.65:
            warnings.append("MARKET_MAKER_LIKE")
        elif buy_share >= 0.8 or buy_share <= 0.2:
            warnings.append("DIRECTIONAL_HOLDER")
    return list(dict.fromkeys(warnings))


def _avg_signed(rows: list[TradeMarkout]) -> float | None:
    values = [row.signed_markout for row in rows if row.signed_markout is not None]
    return (sum(values) / len(values)) if values else None


def _median_signed(rows: list[TradeMarkout]) -> float | None:
    values = [row.signed_markout for row in rows if row.signed_markout is not None]
    return float(median(values)) if values else None


def _hit_rate(rows: list[TradeMarkout]) -> float | None:
    values = [row.signed_markout for row in rows if row.signed_markout is not None]
    if not values:
        return None
    return sum(1 for value in values if value > 0) / len(values)


def _volume_weighted_markout(rows: list[TradeMarkout]) -> float | None:
    total_size = sum(row.trade_size for row in rows if row.signed_markout is not None)
    if total_size <= 0:
        return None
    return sum((row.signed_markout or 0.0) * row.trade_size for row in rows) / total_size


def _sum_notional(rows: list[TradeMarkout]) -> float | None:
    values = [row.notional_markout for row in rows if row.notional_markout is not None]
    return sum(values) if values else None


def _markout_trade_key(row: TradeMarkout) -> tuple[Any, ...]:
    return (
        row.proxy_wallet,
        row.condition_id,
        row.asset,
        row.side,
        row.outcome,
        row.outcome_index,
        row.trade_timestamp,
        f"{row.trade_price:.12g}",
        f"{row.trade_size:.12g}",
    )


def _normalize_horizons(horizons_seconds: Iterable[int] | str) -> list[int]:
    if isinstance(horizons_seconds, str):
        raw_items = [item.strip() for item in horizons_seconds.split(",")]
    else:
        raw_items = list(horizons_seconds)
    horizons: list[int] = []
    for item in raw_items:
        try:
            parsed = int(item)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            horizons.append(parsed)
    return list(dict.fromkeys(horizons)) or list(DEFAULT_HORIZONS_SECONDS)


def _parse_timestamp(value: str | datetime | None) -> datetime | None:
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
        if numeric > 10_000_000_000:
            numeric = numeric / 1000
        return datetime.fromtimestamp(numeric, tz=timezone.utc)
    except (TypeError, ValueError):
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
    "BAD_SIDE",
    "BAD_TRADE_PRICE",
    "DEFAULT_HORIZONS_SECONDS",
    "MISSING_BBO",
    "NO_FUTURE_SNAPSHOT",
    "NO_SNAPSHOT_FOR_ASSET",
    "OK",
    "SNAPSHOT_TOO_FAR",
    "compute_trade_markouts",
    "load_wallet_trades_csv",
    "run_smart_wallet_markout_analysis",
    "summarize_wallet_markouts",
    "summary_wallet_markouts",
]
