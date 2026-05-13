"""Systematic wallet behavior heuristics for smart-wallet research artifacts.

This module is deliberately descriptive and research-only. It consumes local
trade/profile/position CSV data and emits transparent wallet-level flow
features. It does not authenticate, sign, place orders, cancel orders, manage
keys, touch brokers, integrate with execution/paper modules, or make identity
claims about a wallet being a bot/person.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

SYSTEMATIC_FEATURE_COLUMNS = [
    "proxy_wallet",
    "n_trades",
    "n_markets",
    "n_assets",
    "n_outcomes",
    "gross_volume",
    "total_size",
    "avg_trade_size",
    "median_trade_size",
    "std_trade_size",
    "trade_size_cv",
    "repeated_size_ratio",
    "buy_trades",
    "sell_trades",
    "buy_sell_balance",
    "dominant_side_ratio",
    "first_trade_ts",
    "last_trade_ts",
    "active_duration_seconds",
    "median_interarrival_seconds",
    "interarrival_cv",
    "trades_per_hour",
    "unique_price_levels",
    "price_band_min",
    "price_band_max",
    "price_band_width",
    "avg_price",
    "realized_pnl",
    "total_pnl",
    "pnl_per_gross_volume",
    "low_sample",
    "no_trades_found",
    "systematic_behavior_score",
    "classification",
]

LOW_SAMPLE_TRADE_THRESHOLD = 5
NO_TRADES_FOUND = "NO_TRADES_FOUND"
LOW_SAMPLE = "LOW_SAMPLE"
SYSTEMATIC_TAKER_CANDIDATE = "SYSTEMATIC_TAKER_CANDIDATE"
MARKET_MAKER_LIKE = "MARKET_MAKER_LIKE"
DIRECTIONAL_HOLDER = "DIRECTIONAL_HOLDER"
NOISY_ACTIVE = "NOISY_ACTIVE"
UNKNOWN = "UNKNOWN"


_COLUMN_ALIASES = {
    "proxywallet": "proxy_wallet",
    "proxy_wallet": "proxy_wallet",
    "wallet": "proxy_wallet",
    "address": "proxy_wallet",
    "user": "proxy_wallet",
    "conditionid": "condition_id",
    "condition_id": "condition_id",
    "marketid": "condition_id",
    "market_id": "condition_id",
    "market": "condition_id",
    "assetid": "asset",
    "asset_id": "asset",
    "tokenid": "asset",
    "token_id": "asset",
    "token": "asset",
    "asset": "asset",
    "tradeprice": "price",
    "trade_price": "price",
    "price": "price",
    "tradesize": "size",
    "trade_size": "size",
    "shares": "size",
    "quantity": "size",
    "qty": "size",
    "size": "size",
    "tradeside": "side",
    "trade_side": "side",
    "side": "side",
    "createdat": "timestamp",
    "created_at": "timestamp",
    "tradetimestamp": "timestamp",
    "trade_timestamp": "timestamp",
    "time": "timestamp",
    "timestamp": "timestamp",
    "outcomename": "outcome",
    "outcome_name": "outcome",
    "outcome": "outcome",
    "realizedpnl": "realized_pnl",
    "realized_pnl": "realized_pnl",
    "totalpnl": "total_pnl",
    "total_pnl": "total_pnl",
    "currentvalue": "current_value",
    "current_value": "current_value",
    "cashpnl": "cash_pnl",
    "cash_pnl": "cash_pnl",
    "samplewarning": "sample_warning",
    "sample_warning": "sample_warning",
    "concentrationwarning": "concentration_warning",
    "concentration_warning": "concentration_warning",
    "warnings": "warnings",
    "warning": "warnings",
}


def build_systematic_wallet_features(
    trades_df: pd.DataFrame,
    profiles_df: pd.DataFrame | None = None,
    positions_df: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Build transparent wallet-level systematic behavior features.

    The output is one row per ``proxy_wallet`` found in trades, profiles, or
    positions. The score is a fixed heuristic for research triage only; it is
    not a model, identity attribution, tradable alpha, or execution signal.
    """
    trades = _prepare_trades(trades_df)
    profiles = _normalize_frame(profiles_df)
    positions = _normalize_frame(positions_df)

    wallets = _wallets_from(trades, profiles, positions)
    if not wallets:
        return _empty_features()

    financials = _wallet_financials(profiles, positions, trades)
    position_dimensions = _position_dimensions(positions, profiles)
    rows: list[dict[str, Any]] = []
    for wallet in sorted(wallets):
        wallet_trades = trades[trades["proxy_wallet"] == wallet] if not trades.empty else trades
        wallet_positions = positions[positions["proxy_wallet"].astype(str) == wallet] if "proxy_wallet" in positions.columns else pd.DataFrame()
        wallet_profiles = profiles[profiles["proxy_wallet"].astype(str) == wallet] if "proxy_wallet" in profiles.columns else pd.DataFrame()
        rows.append(_features_for_wallet(wallet, wallet_trades, wallet_positions, wallet_profiles, financials.get(wallet, {}), position_dimensions.get(wallet, {})))

    features = pd.DataFrame(rows, columns=SYSTEMATIC_FEATURE_COLUMNS)
    return _finalize_features(features)


def write_systematic_wallet_report(
    features_df: pd.DataFrame,
    output_dir: str | Path,
    *,
    title: str = "Systematic Wallet Behavior Report",
    context: str = "",
) -> dict[str, Path]:
    """Write systematic wallet behavior features CSV and Markdown report."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    features_path = output / "smart_wallet_systematic_features.csv"
    report_path = output / "smart_wallet_systematic_report.md"

    features = _finalize_features(features_df if features_df is not None else _empty_features())
    features.to_csv(features_path, index=False)
    report_path.write_text(_render_systematic_report(features, title=title, context=context), encoding="utf-8")
    return {"features_csv": features_path, "report_md": report_path}


def _features_for_wallet(
    wallet: str,
    trades: pd.DataFrame,
    positions: pd.DataFrame,
    profiles: pd.DataFrame,
    financials: dict[str, float | None],
    position_dimensions: dict[str, int],
) -> dict[str, Any]:
    n_trades = int(len(trades))
    no_trades_found = n_trades == 0 or _has_warning(profiles, positions, warning=NO_TRADES_FOUND)
    low_sample = n_trades < LOW_SAMPLE_TRADE_THRESHOLD

    sizes = pd.to_numeric(trades.get("size", pd.Series(dtype=float)), errors="coerce").abs() if not trades.empty else pd.Series(dtype=float)
    prices = pd.to_numeric(trades.get("price", pd.Series(dtype=float)), errors="coerce") if not trades.empty else pd.Series(dtype=float)
    valid_sizes = sizes.dropna()
    valid_prices = prices.dropna()
    gross_volume_series = (sizes.fillna(0.0) * prices.fillna(0.0)).abs()
    gross_volume = _safe_float(gross_volume_series.sum(), 0.0)
    total_size = _safe_float(sizes.fillna(0.0).sum(), 0.0)
    avg_trade_size = _safe_float(valid_sizes.mean()) if not valid_sizes.empty else math.nan
    median_trade_size = _safe_float(valid_sizes.median()) if not valid_sizes.empty else math.nan
    std_trade_size = _safe_float(valid_sizes.std(ddof=0), 0.0) if len(valid_sizes) > 1 else 0.0
    trade_size_cv = _safe_div(std_trade_size, avg_trade_size)
    repeated_size_ratio = _repeated_size_ratio(sizes, n_trades)

    side = trades.get("side", pd.Series(dtype=str)).fillna("").astype(str).str.upper() if not trades.empty else pd.Series(dtype=str)
    buy_trades = int(side.eq("BUY").sum()) if n_trades else 0
    sell_trades = int(side.eq("SELL").sum()) if n_trades else 0
    buy_sell_balance = _safe_div(buy_trades - sell_trades, n_trades, default=0.0)
    dominant_side_ratio = _safe_div(max(buy_trades, sell_trades), n_trades, default=0.0)

    timestamps = _sorted_timestamps(trades.get("timestamp", pd.Series(dtype=object))) if not trades.empty else pd.Series(dtype="datetime64[ns, UTC]")
    first_trade_ts = _iso_or_empty(timestamps.iloc[0]) if len(timestamps) else ""
    last_trade_ts = _iso_or_empty(timestamps.iloc[-1]) if len(timestamps) else ""
    active_duration_seconds = _active_seconds(timestamps)
    median_interarrival_seconds, interarrival_cv = _interarrival_stats(timestamps)
    trades_per_hour = _safe_div(n_trades, active_duration_seconds / 3600.0, default=0.0) if active_duration_seconds > 0 else 0.0

    n_markets = _nunique(trades, "condition_id") if n_trades else int(position_dimensions.get("n_markets", 0))
    n_assets = _nunique(trades, "asset") if n_trades else int(position_dimensions.get("n_assets", 0))
    n_outcomes = _nunique(trades, "outcome") if n_trades else int(position_dimensions.get("n_outcomes", 0))

    unique_price_levels = int(valid_prices.round(4).nunique()) if not valid_prices.empty else 0
    price_band_min = _safe_float(valid_prices.min()) if not valid_prices.empty else math.nan
    price_band_max = _safe_float(valid_prices.max()) if not valid_prices.empty else math.nan
    price_band_width = _safe_float(price_band_max - price_band_min) if _is_finite(price_band_min) and _is_finite(price_band_max) else math.nan
    avg_price = _safe_float(valid_prices.mean()) if not valid_prices.empty else math.nan

    realized_pnl = financials.get("realized_pnl")
    total_pnl = financials.get("total_pnl")
    pnl_base = realized_pnl if _is_finite(realized_pnl) else total_pnl
    pnl_per_gross_volume = _safe_div(pnl_base, gross_volume) if _is_finite(pnl_base) and gross_volume > 0 else math.nan

    one_off_huge_position = _one_off_huge_position(n_trades=n_trades, gross_volume=gross_volume, profiles=profiles, positions=positions)
    score = _systematic_score(
        n_trades=n_trades,
        gross_volume=gross_volume,
        repeated_size_ratio=repeated_size_ratio,
        median_interarrival_seconds=median_interarrival_seconds,
        interarrival_cv=interarrival_cv,
        n_markets=n_markets,
        low_sample=low_sample,
        no_trades_found=no_trades_found,
        one_off_huge_position=one_off_huge_position,
    )
    classification = _classification(
        n_trades=n_trades,
        no_trades_found=no_trades_found,
        low_sample=low_sample,
        score=score,
        repeated_size_ratio=repeated_size_ratio,
        median_interarrival_seconds=median_interarrival_seconds,
        interarrival_cv=interarrival_cv,
        buy_trades=buy_trades,
        sell_trades=sell_trades,
        dominant_side_ratio=dominant_side_ratio,
        unique_price_levels=unique_price_levels,
        n_markets=n_markets,
    )

    return {
        "proxy_wallet": str(wallet),
        "n_trades": n_trades,
        "n_markets": n_markets,
        "n_assets": n_assets,
        "n_outcomes": n_outcomes,
        "gross_volume": gross_volume,
        "total_size": total_size,
        "avg_trade_size": avg_trade_size,
        "median_trade_size": median_trade_size,
        "std_trade_size": std_trade_size,
        "trade_size_cv": trade_size_cv,
        "repeated_size_ratio": repeated_size_ratio,
        "buy_trades": buy_trades,
        "sell_trades": sell_trades,
        "buy_sell_balance": buy_sell_balance,
        "dominant_side_ratio": dominant_side_ratio,
        "first_trade_ts": first_trade_ts,
        "last_trade_ts": last_trade_ts,
        "active_duration_seconds": active_duration_seconds,
        "median_interarrival_seconds": median_interarrival_seconds,
        "interarrival_cv": interarrival_cv,
        "trades_per_hour": trades_per_hour,
        "unique_price_levels": unique_price_levels,
        "price_band_min": price_band_min,
        "price_band_max": price_band_max,
        "price_band_width": price_band_width,
        "avg_price": avg_price,
        "realized_pnl": realized_pnl if realized_pnl is not None else math.nan,
        "total_pnl": total_pnl if total_pnl is not None else math.nan,
        "pnl_per_gross_volume": pnl_per_gross_volume,
        "low_sample": bool(low_sample),
        "no_trades_found": bool(no_trades_found),
        "systematic_behavior_score": score,
        "classification": classification,
    }


def _systematic_score(
    *,
    n_trades: int,
    gross_volume: float,
    repeated_size_ratio: float,
    median_interarrival_seconds: float,
    interarrival_cv: float,
    n_markets: int,
    low_sample: bool,
    no_trades_found: bool,
    one_off_huge_position: bool,
) -> float:
    if no_trades_found or n_trades <= 0:
        return 0.0

    activity_component = 30.0 * _log_scale(n_trades, cap=50.0)
    volume_component = 15.0 * _log_scale(gross_volume, cap=10_000.0)
    repeated_component = 20.0 * _clip(repeated_size_ratio, 0.0, 1.0)
    if n_trades >= 3 and _is_finite(interarrival_cv) and _is_finite(median_interarrival_seconds) and median_interarrival_seconds > 0:
        regularity = 1.0 - _clip(interarrival_cv, 0.0, 2.0) / 2.0
    else:
        regularity = 0.0
    regular_component = 20.0 * regularity
    multi_market_component = 15.0 * _clip((n_markets - 1) / 4.0, 0.0, 1.0)

    score = activity_component + volume_component + repeated_component + regular_component + multi_market_component
    if low_sample:
        score *= _clip((n_trades / LOW_SAMPLE_TRADE_THRESHOLD) * 0.70, 0.0, 0.70)
    if one_off_huge_position:
        score *= 0.45
    return round(_clip(score, 0.0, 100.0), 2)


def _classification(
    *,
    n_trades: int,
    no_trades_found: bool,
    low_sample: bool,
    score: float,
    repeated_size_ratio: float,
    median_interarrival_seconds: float,
    interarrival_cv: float,
    buy_trades: int,
    sell_trades: int,
    dominant_side_ratio: float,
    unique_price_levels: int,
    n_markets: int,
) -> str:
    if no_trades_found:
        return NO_TRADES_FOUND
    if low_sample:
        return LOW_SAMPLE

    regular_timing = _is_finite(interarrival_cv) and _is_finite(median_interarrival_seconds) and median_interarrival_seconds > 0 and interarrival_cv <= 0.75
    two_sided = buy_trades > 0 and sell_trades > 0
    if two_sided and dominant_side_ratio <= 0.65 and unique_price_levels >= 3:
        return MARKET_MAKER_LIKE
    if score >= 55.0 and (repeated_size_ratio >= 0.35 or regular_timing):
        return SYSTEMATIC_TAKER_CANDIDATE
    if dominant_side_ratio >= 0.85 and n_markets <= 2:
        return DIRECTIONAL_HOLDER
    if n_trades >= LOW_SAMPLE_TRADE_THRESHOLD and score >= 25.0:
        return NOISY_ACTIVE
    return UNKNOWN


def _prepare_trades(frame: pd.DataFrame | None) -> pd.DataFrame:
    trades = _normalize_frame(frame)
    if trades.empty or "proxy_wallet" not in trades.columns:
        return pd.DataFrame(columns=["proxy_wallet", "condition_id", "asset", "outcome", "side", "size", "price", "timestamp"])

    output = pd.DataFrame(index=trades.index)
    output["proxy_wallet"] = trades["proxy_wallet"].map(_string_or_empty)
    for column in ["condition_id", "asset", "outcome", "side"]:
        output[column] = trades[column].map(_string_or_empty) if column in trades.columns else ""
    output["size"] = pd.to_numeric(trades["size"], errors="coerce") if "size" in trades.columns else math.nan
    output["price"] = pd.to_numeric(trades["price"], errors="coerce") if "price" in trades.columns else math.nan
    output["timestamp"] = trades["timestamp"] if "timestamp" in trades.columns else pd.Series([pd.NaT] * len(trades), index=trades.index)
    output = output[output["proxy_wallet"].astype(str).str.strip().ne("")].copy()
    return output.reset_index(drop=True)


def _normalize_frame(frame: pd.DataFrame | None) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame()
    normalized = frame.copy()
    columns: list[str] = []
    seen: dict[str, int] = {}
    for column in normalized.columns:
        base = _COLUMN_ALIASES.get(_to_snake(str(column)), _to_snake(str(column)))
        count = seen.get(base, 0)
        seen[base] = count + 1
        columns.append(base if count == 0 else f"{base}_{count + 1}")
    normalized.columns = columns
    if "proxy_wallet" in normalized.columns:
        normalized["proxy_wallet"] = normalized["proxy_wallet"].map(_string_or_empty)
    return normalized


def _wallets_from(*frames: pd.DataFrame) -> set[str]:
    wallets: set[str] = set()
    for frame in frames:
        if frame.empty or "proxy_wallet" not in frame.columns:
            continue
        wallets.update(str(value).strip() for value in frame["proxy_wallet"].dropna().tolist() if str(value).strip())
    return wallets


def _wallet_financials(*frames: pd.DataFrame) -> dict[str, dict[str, float | None]]:
    result: dict[str, dict[str, float | None]] = {}
    for frame in frames:
        if frame.empty or "proxy_wallet" not in frame.columns:
            continue
        value_cols = [column for column in ["realized_pnl", "total_pnl"] if column in frame.columns]
        if not value_cols:
            continue
        prepared = frame[["proxy_wallet", *value_cols]].copy()
        for column in value_cols:
            prepared[column] = pd.to_numeric(prepared[column], errors="coerce")
        grouped = prepared.groupby("proxy_wallet", dropna=False)[value_cols].sum(min_count=1)
        for wallet, row in grouped.iterrows():
            wallet_key = str(wallet).strip()
            if not wallet_key or wallet_key in result:
                continue
            result[wallet_key] = {
                "realized_pnl": _nullable_float(row.get("realized_pnl")),
                "total_pnl": _nullable_float(row.get("total_pnl")),
            }
    return result


def _position_dimensions(*frames: pd.DataFrame) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for frame in frames:
        if frame.empty or "proxy_wallet" not in frame.columns:
            continue
        for wallet, group in frame.groupby("proxy_wallet", dropna=False):
            wallet_key = str(wallet).strip()
            if not wallet_key or wallet_key in result:
                continue
            result[wallet_key] = {
                "n_markets": _nunique(group, "condition_id"),
                "n_assets": _nunique(group, "asset"),
                "n_outcomes": _nunique(group, "outcome"),
            }
    return result


def _has_warning(*frames: pd.DataFrame, warning: str) -> bool:
    needle = warning.upper()
    for frame in frames:
        if frame.empty:
            continue
        for column in ["sample_warning", "concentration_warning", "warnings"]:
            if column not in frame.columns:
                continue
            if frame[column].fillna("").astype(str).str.upper().str.contains(needle, regex=False).any():
                return True
    return False


def _one_off_huge_position(*, n_trades: int, gross_volume: float, profiles: pd.DataFrame, positions: pd.DataFrame) -> bool:
    if n_trades > 2:
        return False
    current_values: list[float] = []
    for frame in [profiles, positions]:
        if not frame.empty and "current_value" in frame.columns:
            current_values.extend(pd.to_numeric(frame["current_value"], errors="coerce").abs().dropna().tolist())
    current_abs = float(sum(current_values)) if current_values else 0.0
    return bool(current_abs > 0 and current_abs >= max(gross_volume * 3.0, 1_000.0))


def _repeated_size_ratio(sizes: pd.Series, n_trades: int) -> float:
    if n_trades <= 0 or sizes.empty:
        return 0.0
    valid = pd.to_numeric(sizes, errors="coerce").dropna().abs()
    valid = valid[valid > 0]
    if valid.empty:
        return 0.0
    normalized = valid.round(8).astype(str)
    counts = normalized.value_counts()
    repeated_rows = int(normalized.map(counts).gt(1).sum())
    return round(_safe_div(repeated_rows, n_trades, default=0.0), 6)


def _sorted_timestamps(series: pd.Series) -> pd.Series:
    if series.empty:
        return pd.Series(dtype="datetime64[ns, UTC]")
    parsed = series.map(_parse_timestamp)
    parsed = pd.to_datetime(parsed, errors="coerce", utc=True)
    return pd.Series(parsed).dropna().sort_values().reset_index(drop=True)


def _parse_timestamp(value: Any) -> pd.Timestamp | pd.NaT:
    if value is None:
        return pd.NaT
    try:
        if pd.isna(value):
            return pd.NaT
    except (TypeError, ValueError):
        pass
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return _timestamp_from_epoch(float(value))
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return pd.NaT
    numeric_text = text.replace(".", "", 1).replace("-", "", 1)
    if numeric_text.isdigit():
        try:
            return _timestamp_from_epoch(float(text))
        except ValueError:
            return pd.NaT
    try:
        return pd.to_datetime(text, errors="coerce", utc=True)
    except (TypeError, ValueError, OverflowError):
        return pd.NaT


def _timestamp_from_epoch(value: float) -> pd.Timestamp | pd.NaT:
    magnitude = abs(value)
    unit = "s"
    if magnitude >= 1e14:
        unit = "ns"
    elif magnitude >= 1e11:
        unit = "ms"
    elif magnitude >= 1e9:
        unit = "s"
    try:
        return pd.to_datetime(value, unit=unit, errors="coerce", utc=True)
    except (TypeError, ValueError, OverflowError):
        return pd.NaT


def _active_seconds(timestamps: pd.Series) -> float:
    if len(timestamps) < 2:
        return 0.0
    seconds = (timestamps.iloc[-1] - timestamps.iloc[0]).total_seconds()
    return round(max(float(seconds), 0.0), 6)


def _interarrival_stats(timestamps: pd.Series) -> tuple[float, float]:
    if len(timestamps) < 2:
        return math.nan, math.nan
    diffs = timestamps.diff().dropna().map(lambda value: max(float(value.total_seconds()), 0.0))
    if diffs.empty:
        return math.nan, math.nan
    median = _safe_float(diffs.median())
    mean = _safe_float(diffs.mean())
    std = _safe_float(diffs.std(ddof=0), 0.0) if len(diffs) > 1 else 0.0
    cv = _safe_div(std, mean) if mean > 0 else 0.0
    return median, cv


def _nunique(frame: pd.DataFrame, column: str) -> int:
    if frame.empty or column not in frame.columns:
        return 0
    values = frame[column].dropna().astype(str).str.strip()
    values = values[values.ne("") & values.str.lower().ne("nan")]
    return int(values.nunique())


def _finalize_features(features: pd.DataFrame) -> pd.DataFrame:
    if features is None or features.empty:
        return _empty_features()
    output = features.copy()
    for column in SYSTEMATIC_FEATURE_COLUMNS:
        if column not in output.columns:
            output[column] = math.nan
    output = output[SYSTEMATIC_FEATURE_COLUMNS]
    output["proxy_wallet"] = output["proxy_wallet"].map(_string_or_empty)
    int_columns = ["n_trades", "n_markets", "n_assets", "n_outcomes", "buy_trades", "sell_trades", "unique_price_levels"]
    for column in int_columns:
        output[column] = pd.to_numeric(output[column], errors="coerce").fillna(0).astype(int)
    float_columns = [
        "gross_volume",
        "total_size",
        "avg_trade_size",
        "median_trade_size",
        "std_trade_size",
        "trade_size_cv",
        "repeated_size_ratio",
        "buy_sell_balance",
        "dominant_side_ratio",
        "active_duration_seconds",
        "median_interarrival_seconds",
        "interarrival_cv",
        "trades_per_hour",
        "price_band_min",
        "price_band_max",
        "price_band_width",
        "avg_price",
        "realized_pnl",
        "total_pnl",
        "pnl_per_gross_volume",
        "systematic_behavior_score",
    ]
    for column in float_columns:
        output[column] = pd.to_numeric(output[column], errors="coerce")
    for column in ["low_sample", "no_trades_found"]:
        output[column] = output[column].map(_bool_or_false).astype(bool)
    output["classification"] = output["classification"].fillna(UNKNOWN).astype(str)
    return output.sort_values(["systematic_behavior_score", "n_trades", "gross_volume"], ascending=[False, False, False]).reset_index(drop=True)


def _empty_features() -> pd.DataFrame:
    return pd.DataFrame(columns=SYSTEMATIC_FEATURE_COLUMNS)


def _render_systematic_report(features: pd.DataFrame, *, title: str, context: str) -> str:
    generated = datetime.now(timezone.utc).isoformat()
    candidate_labels = {SYSTEMATIC_TAKER_CANDIDATE, MARKET_MAKER_LIKE}
    active = _active_wallets(features)
    repeated = active[active.get("repeated_size_ratio", pd.Series(dtype=float)) >= 0.50] if not active.empty else pd.DataFrame()
    regular = active[
        (pd.to_numeric(active.get("interarrival_cv", pd.Series(dtype=float)), errors="coerce") <= 0.50)
        & (pd.to_numeric(active.get("median_interarrival_seconds", pd.Series(dtype=float)), errors="coerce") > 0)
    ] if not active.empty else pd.DataFrame()
    multi_market = active[active.get("n_markets", pd.Series(dtype=float)) >= 2] if not active.empty else pd.DataFrame()
    candidate_count = int(features.get("classification", pd.Series(dtype=str)).isin(candidate_labels).sum()) if not features.empty else 0
    low_sample_count = int(features.get("low_sample", pd.Series(dtype=bool)).fillna(False).astype(bool).sum()) if not features.empty else 0
    no_trades_count = int(features.get("no_trades_found", pd.Series(dtype=bool)).fillna(False).astype(bool).sum()) if not features.empty else 0

    table_columns = [
        "proxy_wallet",
        "classification",
        "systematic_behavior_score",
        "n_trades",
        "gross_volume",
        "repeated_size_ratio",
        "median_interarrival_seconds",
        "interarrival_cv",
        "buy_sell_balance",
        "n_markets",
        "realized_pnl",
        "low_sample",
        "no_trades_found",
    ]
    return "\n".join(
        [
            f"# {title}",
            "",
            f"Generated at: `{generated}`",
            *( [f"Context: {context}", ""] if context else [] ),
            "## Safety and interpretation",
            "- This is systematic wallet behavior research over local artifacts only.",
            "- Wallet-level flow labels are candidate behavioral labels, not proof of bot identity, person identity, or entity attribution.",
            "- The systematic_behavior_score is a transparent heuristic for triage, not a model, not tradable alpha, and not execution readiness.",
            "- No auth, private keys, signing, orders, cancellations, broker, execution, copy-trading, paper, or live trading logic is involved.",
            "",
            "## Summary",
            f"- wallets: {len(features)}",
            f"- active wallets (n_trades >= {LOW_SAMPLE_TRADE_THRESHOLD}): {len(active)}",
            f"- candidate systematic wallets: {candidate_count}",
            f"- repeated-size active wallets: {len(repeated)}",
            f"- regular-timing active wallets: {len(regular)}",
            f"- multi-market active wallets: {len(multi_market)}",
            f"- low_sample wallets: {low_sample_count}",
            f"- no_trades_found wallets: {no_trades_count}",
            "",
            "## Top by systematic behavior score",
            _markdown_table(features.sort_values("systematic_behavior_score", ascending=False).head(15), table_columns),
            "",
            "## Top by n_trades",
            _markdown_table(features.sort_values(["n_trades", "systematic_behavior_score"], ascending=[False, False]).head(15), table_columns),
            "",
            "## Top by gross_volume",
            _markdown_table(features.sort_values(["gross_volume", "systematic_behavior_score"], ascending=[False, False]).head(15), table_columns),
            "",
            "## Repeated-size wallets",
            _markdown_table(repeated.sort_values(["repeated_size_ratio", "n_trades"], ascending=[False, False]).head(15), table_columns),
            "",
            "## Regular-timing wallets",
            _markdown_table(regular.sort_values(["interarrival_cv", "n_trades"], ascending=[True, False]).head(15), table_columns),
            "",
            "## Multi-market wallets",
            _markdown_table(multi_market.sort_values(["n_markets", "systematic_behavior_score"], ascending=[False, False]).head(15), table_columns),
            "",
            "## Warnings / limitations",
            "- Low samples and no-trade wallets are explicitly flagged and should not be over-interpreted.",
            "- PnL fields are optional upstream descriptive fields; systematic behavior scoring does not depend on PnL.",
            "- Taker-only collection can miss maker-side inventory behavior and may bias wallet-level flow interpretation.",
            "- One market/run is not enough to infer stable cross-market behavior.",
            "- Repeated sizes and regular timing are execution-style heuristics, not identity claims and not proof of automation.",
            "- Candidate systematic wallet labels are conservative triage labels for further research only.",
            "",
        ]
    )


def _active_wallets(features: pd.DataFrame) -> pd.DataFrame:
    if features.empty or "n_trades" not in features.columns:
        return pd.DataFrame()
    return features[pd.to_numeric(features["n_trades"], errors="coerce").fillna(0) >= LOW_SAMPLE_TRADE_THRESHOLD].copy()


def _markdown_table(frame: pd.DataFrame, columns: list[str]) -> str:
    if frame is None or frame.empty:
        return "_No rows._"
    available = [column for column in columns if column in frame.columns]
    if not available:
        return "_No columns._"
    lines = ["| " + " | ".join(available) + " |", "| " + " | ".join(["---"] * len(available)) + " |"]
    for _, row in frame[available].iterrows():
        lines.append("| " + " | ".join(_fmt_md(row.get(column)) for column in available) + " |")
    return "\n".join(lines)


def _fmt_md(value: Any) -> str:
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str).replace("|", "\\|")[:200]
    return str(value).replace("|", "\\|")[:200]


def _to_snake(value: str) -> str:
    stripped = value.strip()
    stripped = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stripped)
    stripped = re.sub(r"[^0-9a-zA-Z]+", "_", stripped)
    stripped = re.sub(r"_+", "_", stripped).strip("_").lower()
    return stripped


def _string_or_empty(value: Any) -> str:
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _safe_float(value: Any, default: float = math.nan) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return float(number)


def _nullable_float(value: Any) -> float | None:
    number = _safe_float(value)
    return number if _is_finite(number) else None


def _safe_div(numerator: Any, denominator: Any, default: float = math.nan) -> float:
    num = _safe_float(numerator)
    den = _safe_float(denominator)
    if not _is_finite(num) or not _is_finite(den) or abs(den) < 1e-12:
        return default
    return float(num / den)


def _is_finite(value: Any) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def _clip(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _log_scale(value: float, *, cap: float) -> float:
    value = max(_safe_float(value, 0.0), 0.0)
    cap = max(cap, 1.0)
    return _clip(math.log1p(value) / math.log1p(cap), 0.0, 1.0)


def _bool_or_false(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def _iso_or_empty(value: Any) -> str:
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return ""
    if pd.isna(ts):
        return ""
    if ts.tzinfo is None:
        ts = ts.tz_localize(timezone.utc)
    return ts.isoformat()


__all__ = [
    "DIRECTIONAL_HOLDER",
    "LOW_SAMPLE",
    "LOW_SAMPLE_TRADE_THRESHOLD",
    "MARKET_MAKER_LIKE",
    "NOISY_ACTIVE",
    "NO_TRADES_FOUND",
    "SYSTEMATIC_FEATURE_COLUMNS",
    "SYSTEMATIC_TAKER_CANDIDATE",
    "UNKNOWN",
    "build_systematic_wallet_features",
    "write_systematic_wallet_report",
]
