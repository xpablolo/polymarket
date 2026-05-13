"""Universe-scale aggregation for public smart-wallet wallet-level flow.

All outputs are descriptive research artifacts. Scores and tiers are triage
helpers only: they are not proof of bot/person identity and not proof of
tradable alpha.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd

from pm_sports.research.smart_wallets.universe.strategy_inference import (
    MARKET_MAKER_LIKE,
    MICRO_SCALPER_LIKE,
    SYSTEMATIC_TAKER_CANDIDATE,
    infer_wallet_strategy,
)

TRADE_COLUMNS = [
    "proxy_wallet",
    "side",
    "asset",
    "condition_id",
    "size",
    "price",
    "timestamp",
    "title",
    "slug",
    "event_slug",
    "outcome",
    "outcome_index",
    "name",
    "pseudonym",
    "transaction_hash",
    "source_market_index",
    "source_collection_status",
]

WALLET_FEATURE_COLUMNS = [
    "proxy_wallet",
    "short_wallet",
    "n_markets_seen",
    "condition_ids_seen",
    "categories_seen",
    "n_categories_seen",
    "total_trades",
    "buy_trades",
    "sell_trades",
    "buy_sell_balance",
    "dominant_side_ratio",
    "total_gross_volume",
    "total_size",
    "avg_trade_size",
    "median_trade_size",
    "std_trade_size",
    "trade_size_cv",
    "repeated_size_ratio",
    "n_assets",
    "n_outcomes",
    "unique_price_levels",
    "price_band_min",
    "price_band_max",
    "price_band_width",
    "avg_price",
    "first_trade_ts",
    "last_trade_ts",
    "active_duration_seconds",
    "median_interarrival_seconds",
    "interarrival_cv",
    "trades_per_hour",
    "market_concentration_hhi",
    "market_volume_concentration_hhi",
    "dominant_market_trade_ratio",
    "dominant_market_gross_volume_ratio",
    "dominant_condition_id",
    "dominant_market_trades",
    "dominant_market_gross_volume",
    "universe_research_score",
]

STRATEGY_FEATURE_COLUMNS = [
    *WALLET_FEATURE_COLUMNS,
    "classification",
    "reason_short",
    "reason_long",
    "confidence",
    "next_research_action",
]

WATCHLIST_COLUMNS = [
    "tier",
    "proxy_wallet",
    "short_wallet",
    "classification",
    "confidence",
    "n_markets_seen",
    "total_trades",
    "total_gross_volume",
    "universe_research_score",
    "market_concentration_hhi",
    "dominant_market_trade_ratio",
    "repeated_size_ratio",
    "reason_short",
    "tier_reason",
    "next_research_action",
]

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
    "transactionhash": "transaction_hash",
    "transaction_hash": "transaction_hash",
    "txhash": "transaction_hash",
    "hash": "transaction_hash",
    "eventslug": "event_slug",
    "event_slug": "event_slug",
    "slug": "slug",
    "title": "title",
    "question": "title",
    "category": "category",
}

SYSTEMATIC_CLASSIFICATIONS = {SYSTEMATIC_TAKER_CANDIDATE, MARKET_MAKER_LIKE, MICRO_SCALPER_LIKE}


def build_universe_outputs(
    trades: pd.DataFrame,
    market_summary: pd.DataFrame | None = None,
    discovered_markets: pd.DataFrame | None = None,
) -> dict[str, pd.DataFrame]:
    """Build all universe-scale aggregate frames from trade rows."""
    deduped = dedupe_trades(trades)
    market_features = build_market_features(deduped, market_summary=market_summary, discovered_markets=discovered_markets)
    wallet_features = build_wallet_features(deduped, market_metadata=market_features)
    strategy_features = build_strategy_features(wallet_features, deduped)
    watchlist = build_watchlist(strategy_features)
    return {
        "trades": deduped,
        "market_features": market_features,
        "wallet_features": wallet_features,
        "strategy_features": strategy_features,
        "watchlist": watchlist,
    }


def normalize_trades(trades: pd.DataFrame | list[dict[str, Any]] | None) -> pd.DataFrame:
    """Return normalized trade rows with stable columns and scalar types."""
    if trades is None:
        return pd.DataFrame(columns=TRADE_COLUMNS)
    df = pd.DataFrame(trades).copy()
    if df.empty:
        return pd.DataFrame(columns=TRADE_COLUMNS)
    renamed = []
    seen: dict[str, int] = {}
    for column in df.columns:
        base = _COLUMN_ALIASES.get(_to_snake(str(column)), _to_snake(str(column)))
        count = seen.get(base, 0)
        seen[base] = count + 1
        renamed.append(base if count == 0 else f"{base}_{count + 1}")
    df.columns = renamed
    for column in TRADE_COLUMNS:
        if column not in df.columns:
            df[column] = "" if column not in {"size", "price", "outcome_index", "source_market_index"} else math.nan
    for column in ["proxy_wallet", "side", "asset", "condition_id", "timestamp", "title", "slug", "event_slug", "outcome", "name", "pseudonym", "transaction_hash", "source_collection_status"]:
        df[column] = df[column].fillna("").astype(str).str.strip()
    df["side"] = df["side"].str.upper()
    df["size"] = pd.to_numeric(df["size"], errors="coerce").fillna(0.0).astype(float)
    df["price"] = pd.to_numeric(df["price"], errors="coerce").fillna(0.0).astype(float)
    df["outcome_index"] = pd.to_numeric(df["outcome_index"], errors="coerce")
    df["source_market_index"] = pd.to_numeric(df["source_market_index"], errors="coerce")
    df["trade_key"] = df.apply(trade_stable_key, axis=1)
    df["gross_volume"] = (df["size"].abs() * df["price"].abs()).astype(float)
    return df


def dedupe_trades(trades: pd.DataFrame | list[dict[str, Any]] | None) -> pd.DataFrame:
    """Normalize and globally dedupe trade rows by a stable public-data key."""
    df = normalize_trades(trades)
    if df.empty:
        return df
    before = len(df)
    deduped = df.drop_duplicates(subset=["trade_key"], keep="first").copy()
    deduped["duplicate_rows_removed_global"] = before - len(deduped)
    return deduped.reset_index(drop=True)


def trade_stable_key(row: pd.Series | dict[str, Any]) -> str:
    """Return a stable dedupe key for a public trade row."""
    get = row.get if isinstance(row, dict) else row.get
    tx_hash = str(get("transaction_hash", "") or "").strip().lower()
    wallet = str(get("proxy_wallet", "") or "").strip().lower()
    condition = str(get("condition_id", "") or "").strip().lower()
    asset = str(get("asset", "") or "").strip().lower()
    side = str(get("side", "") or "").strip().upper()
    timestamp = str(get("timestamp", "") or "").strip()
    outcome = str(get("outcome", "") or "").strip().lower()
    size = _stable_number(get("size", 0.0), digits=8)
    price = _stable_number(get("price", 0.0), digits=8)
    if tx_hash:
        return "|".join(["tx", tx_hash, wallet, condition, asset, side, size, price])
    return "|".join(["row", wallet, condition, asset, side, timestamp, outcome, size, price])


def build_wallet_features(trades: pd.DataFrame, market_metadata: pd.DataFrame | None = None) -> pd.DataFrame:
    """Aggregate one row per wallet across the deduped trade universe."""
    df = dedupe_trades(trades)
    if df.empty:
        return pd.DataFrame(columns=WALLET_FEATURE_COLUMNS)

    metadata = _market_metadata_map(market_metadata)
    rows: list[dict[str, Any]] = []
    for wallet, group in df.groupby("proxy_wallet", dropna=False, sort=True):
        wallet_text = str(wallet or "").strip()
        if not wallet_text:
            continue
        group = group.copy()
        n_trades = int(len(group))
        condition_ids = sorted(value for value in group["condition_id"].astype(str).str.strip().unique() if value)
        categories = sorted({metadata.get(cid, {}).get("category", "") for cid in condition_ids} - {""})
        sizes = pd.to_numeric(group["size"], errors="coerce").abs().dropna()
        prices = pd.to_numeric(group["price"], errors="coerce").dropna()
        gross = pd.to_numeric(group.get("gross_volume", pd.Series(dtype=float)), errors="coerce").fillna(0.0)
        side = group["side"].fillna("").astype(str).str.upper()
        buy_trades = int(side.eq("BUY").sum())
        sell_trades = int(side.eq("SELL").sum())
        timestamps = _sorted_timestamps(group.get("timestamp", pd.Series(dtype=object)))
        first_trade_ts = _iso_or_empty(timestamps.iloc[0]) if len(timestamps) else ""
        last_trade_ts = _iso_or_empty(timestamps.iloc[-1]) if len(timestamps) else ""
        active_seconds = _active_seconds(timestamps)
        median_interarrival, interarrival_cv = _interarrival_stats(timestamps)
        market_counts = group.groupby("condition_id", dropna=False).size().sort_values(ascending=False)
        market_gross = group.groupby("condition_id", dropna=False)["gross_volume"].sum().sort_values(ascending=False)
        dominant_condition = str(market_counts.index[0]) if len(market_counts) else ""
        dominant_trades = int(market_counts.iloc[0]) if len(market_counts) else 0
        dominant_gross = float(market_gross.iloc[0]) if len(market_gross) else 0.0
        n_markets = len(condition_ids)
        row = {
            "proxy_wallet": wallet_text,
            "short_wallet": short_wallet(wallet_text),
            "n_markets_seen": n_markets,
            "condition_ids_seen": ";".join(condition_ids),
            "categories_seen": ";".join(categories),
            "n_categories_seen": len(categories),
            "total_trades": n_trades,
            "buy_trades": buy_trades,
            "sell_trades": sell_trades,
            "buy_sell_balance": _safe_div(buy_trades - sell_trades, n_trades, default=0.0),
            "dominant_side_ratio": _safe_div(max(buy_trades, sell_trades), n_trades, default=0.0),
            "total_gross_volume": float(gross.sum()),
            "total_size": float(sizes.sum()) if len(sizes) else 0.0,
            "avg_trade_size": _safe_stat(sizes, "mean"),
            "median_trade_size": _safe_stat(sizes, "median"),
            "std_trade_size": _safe_stat(sizes, "std"),
            "trade_size_cv": _safe_div(_safe_stat(sizes, "std", default=0.0), _safe_stat(sizes, "mean", default=0.0)),
            "repeated_size_ratio": repeated_size_ratio(group["size"]),
            "n_assets": _nunique(group, "asset"),
            "n_outcomes": _nunique(group, "outcome"),
            "unique_price_levels": int(prices.round(4).nunique()) if len(prices) else 0,
            "price_band_min": _safe_stat(prices, "min"),
            "price_band_max": _safe_stat(prices, "max"),
            "price_band_width": _price_band_width(prices),
            "avg_price": _safe_stat(prices, "mean"),
            "first_trade_ts": first_trade_ts,
            "last_trade_ts": last_trade_ts,
            "active_duration_seconds": active_seconds,
            "median_interarrival_seconds": median_interarrival,
            "interarrival_cv": interarrival_cv,
            "trades_per_hour": _trades_per_hour(n_trades, active_seconds),
            "market_concentration_hhi": hhi_from_counts(market_counts.tolist()),
            "market_volume_concentration_hhi": hhi_from_counts(market_gross.tolist()),
            "dominant_market_trade_ratio": _safe_div(dominant_trades, n_trades, default=0.0),
            "dominant_market_gross_volume_ratio": _safe_div(dominant_gross, float(gross.sum()), default=0.0),
            "dominant_condition_id": dominant_condition,
            "dominant_market_trades": dominant_trades,
            "dominant_market_gross_volume": dominant_gross,
        }
        row["universe_research_score"] = universe_research_score(row)
        rows.append(row)

    features = pd.DataFrame(rows)
    if features.empty:
        return pd.DataFrame(columns=WALLET_FEATURE_COLUMNS)
    features = features.reindex(columns=WALLET_FEATURE_COLUMNS)
    return features.sort_values(["universe_research_score", "n_markets_seen", "total_trades", "total_gross_volume"], ascending=[False, False, False, False]).reset_index(drop=True)


def build_strategy_features(wallet_features: pd.DataFrame, trades: pd.DataFrame | None = None) -> pd.DataFrame:
    """Add descriptive strategy classification columns to wallet features."""
    if wallet_features is None or wallet_features.empty:
        return pd.DataFrame(columns=STRATEGY_FEATURE_COLUMNS)
    deduped = dedupe_trades(trades) if trades is not None else pd.DataFrame()
    trade_groups: dict[str, pd.DataFrame] = {}
    if not deduped.empty and "proxy_wallet" in deduped.columns:
        trade_groups = {str(wallet): group.copy() for wallet, group in deduped.groupby("proxy_wallet", sort=False)}
    rows: list[dict[str, Any]] = []
    for _, row in wallet_features.iterrows():
        wallet = str(row.get("proxy_wallet", ""))
        wallet_trades = trade_groups.get(wallet, pd.DataFrame())
        inferred = infer_wallet_strategy(row, wallet_trades)
        out = row.to_dict()
        out.update(inferred)
        rows.append(out)
    result = pd.DataFrame(rows)
    if result.empty:
        return pd.DataFrame(columns=STRATEGY_FEATURE_COLUMNS)
    return result.reindex(columns=STRATEGY_FEATURE_COLUMNS).sort_values(["universe_research_score", "total_trades"], ascending=[False, False]).reset_index(drop=True)


def build_market_features(
    trades: pd.DataFrame,
    market_summary: pd.DataFrame | None = None,
    discovered_markets: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Aggregate one row per market/condition."""
    df = dedupe_trades(trades)
    summary = _normalize_market_like(market_summary)
    discovered = _normalize_market_like(discovered_markets)
    condition_ids = sorted(
        set(_non_empty(df, "condition_id")) | set(_non_empty(summary, "condition_id")) | set(_non_empty(discovered, "condition_id"))
    )
    rows: list[dict[str, Any]] = []
    for condition_id in condition_ids:
        group = df[df["condition_id"].astype(str) == str(condition_id)] if not df.empty else pd.DataFrame()
        summary_row = _first_row(summary, condition_id)
        discovered_row = _first_row(discovered, condition_id)
        merged = {**discovered_row, **summary_row}
        rows.append(
            {
                "condition_id": condition_id,
                "title": _first_value(merged, "title", "question"),
                "slug": _first_value(merged, "slug"),
                "category": _first_value(merged, "category"),
                "active": _first_value(merged, "active"),
                "closed": _first_value(merged, "closed"),
                "volume": _first_value(merged, "volume"),
                "liquidity": _first_value(merged, "liquidity"),
                "source": _first_value(merged, "source"),
                "collection_status": _first_value(merged, "status", "collection_status"),
                "selected_for_collection": _first_value(merged, "selected_for_collection"),
                "reason": _first_value(merged, "reason"),
                "trades_collected": int(len(group)),
                "unique_wallets": int(group["proxy_wallet"].nunique()) if not group.empty and "proxy_wallet" in group.columns else 0,
                "gross_volume_collected": float(pd.to_numeric(group.get("gross_volume", pd.Series(dtype=float)), errors="coerce").fillna(0.0).sum()) if not group.empty else 0.0,
                "first_trade_ts": _first_last_market_ts(group)[0],
                "last_trade_ts": _first_last_market_ts(group)[1],
                "partial": bool(_as_bool(_first_value(merged, "partial", "partial_market_trade_collection"))),
                "pages_fetched": _first_value(merged, "pages_fetched", "market_trade_pages_fetched"),
                "pages_failed": _first_value(merged, "pages_failed", "market_trade_pages_failed"),
                "stop_reason": _first_value(merged, "stop_reason"),
            }
        )
    return pd.DataFrame(rows)


def build_watchlist(strategy_features: pd.DataFrame) -> pd.DataFrame:
    """Build conservative Tier A/B/C watchlist without forcing Tier A."""
    if strategy_features is None or strategy_features.empty:
        return pd.DataFrame(columns=WATCHLIST_COLUMNS)
    rows: list[dict[str, Any]] = []
    for _, row in strategy_features.iterrows():
        n_markets = int(_num(row.get("n_markets_seen"), 0))
        total_trades = int(_num(row.get("total_trades"), 0))
        gross = _num(row.get("total_gross_volume"), 0.0)
        score = _num(row.get("universe_research_score"), 0.0)
        classification = str(row.get("classification") or "")
        confidence = str(row.get("confidence") or "low").lower()
        hhi = _num(row.get("market_concentration_hhi"), 1.0)
        dominant_ratio = _num(row.get("dominant_market_trade_ratio"), 1.0)
        repeated = _num(row.get("repeated_size_ratio"), 0.0)
        not_dominated = dominant_ratio <= 0.75 and hhi <= 0.62
        clear_systematic = classification in SYSTEMATIC_CLASSIFICATIONS or repeated >= 0.45 or score >= 55
        interesting = clear_systematic or n_markets >= 2 or total_trades >= 10 or gross >= 250
        tier = ""
        reason: list[str] = []

        if (
            n_markets >= 5
            and total_trades >= 100
            and gross >= 5000
            and score >= 70
            and confidence in {"medium", "high"}
            and not_dominated
        ):
            tier = "A"
            reason.append("meets strict scale criteria: >=5 markets, >=100 trades, >=$5k gross, high score, medium/high confidence, not one-market dominated")
        elif n_markets >= 2 and total_trades >= 25 and gross >= 500 and clear_systematic:
            tier = "B"
            reason.append("multi-market active wallet-level flow with clear systematic descriptive features")
        elif total_trades >= 5 and interesting:
            tier = "C"
            reason.append("interesting wallet-level flow but lower sample, weaker confidence, or one-market concentration")

        if not tier:
            continue
        reason.extend(
            [
                f"classification={classification or 'UNKNOWN'}",
                f"confidence={confidence}",
                f"markets={n_markets}",
                f"trades={total_trades}",
                f"gross={gross:.2f}",
                f"score={score:.2f}",
                f"dominant_market_ratio={dominant_ratio:.2f}",
            ]
        )
        rows.append(
            {
                "tier": tier,
                "proxy_wallet": row.get("proxy_wallet", ""),
                "short_wallet": row.get("short_wallet") or short_wallet(row.get("proxy_wallet", "")),
                "classification": classification,
                "confidence": confidence,
                "n_markets_seen": n_markets,
                "total_trades": total_trades,
                "total_gross_volume": gross,
                "universe_research_score": score,
                "market_concentration_hhi": hhi,
                "dominant_market_trade_ratio": dominant_ratio,
                "repeated_size_ratio": repeated,
                "reason_short": row.get("reason_short", ""),
                "tier_reason": "; ".join(reason),
                "next_research_action": row.get("next_research_action", ""),
            }
        )
    result = pd.DataFrame(rows)
    if result.empty:
        return pd.DataFrame(columns=WATCHLIST_COLUMNS)
    order = {"A": 0, "B": 1, "C": 2}
    result["_tier_order"] = result["tier"].map(order).fillna(9)
    result = result.sort_values(["_tier_order", "universe_research_score", "n_markets_seen", "total_trades", "total_gross_volume"], ascending=[True, False, False, False, False])
    return result.drop(columns=["_tier_order"]).reindex(columns=WATCHLIST_COLUMNS).reset_index(drop=True)


def write_universe_feature_outputs(outputs: dict[str, pd.DataFrame], output_dir: str | Path) -> dict[str, Path]:
    """Write aggregate feature/watchlist CSV outputs."""
    path = Path(output_dir)
    path.mkdir(parents=True, exist_ok=True)
    mapping = {
        "market_features": path / "smart_wallet_universe_market_features.csv",
        "wallet_features": path / "smart_wallet_universe_wallet_features.csv",
        "strategy_features": path / "smart_wallet_universe_strategy_features.csv",
        "watchlist": path / "smart_wallet_universe_watchlist.csv",
    }
    for key, file_path in mapping.items():
        frame = outputs.get(key, pd.DataFrame())
        frame.to_csv(file_path, index=False)
    return mapping


def universe_research_score(row: dict[str, Any] | pd.Series) -> float:
    """Transparent 0-100 research triage score, not an alpha score."""
    data = row.to_dict() if isinstance(row, pd.Series) else dict(row)
    trades = _num(data.get("total_trades"), 0.0)
    markets = _num(data.get("n_markets_seen"), 0.0)
    gross = _num(data.get("total_gross_volume"), 0.0)
    repeated = _num(data.get("repeated_size_ratio"), 0.0)
    interarrival_cv = _num(data.get("interarrival_cv"), math.nan)
    dominant_side_ratio = _num(data.get("dominant_side_ratio"), 1.0)
    dominant_market_ratio = _num(data.get("dominant_market_trade_ratio"), 1.0)

    trade_component = min(25.0, math.log1p(max(trades, 0.0)) / math.log1p(250.0) * 25.0)
    market_component = min(20.0, math.log1p(max(markets, 0.0)) / math.log1p(10.0) * 20.0)
    volume_component = min(20.0, math.log1p(max(gross, 0.0)) / math.log1p(25_000.0) * 20.0)
    repeated_component = max(0.0, min(15.0, repeated * 15.0))
    timing_component = 0.0
    if math.isfinite(interarrival_cv):
        timing_component = max(0.0, min(10.0, (1.25 - interarrival_cv) / 1.25 * 10.0))
    two_sided_component = max(0.0, min(5.0, (1.0 - abs(dominant_side_ratio - 0.5) * 2.0) * 5.0))
    concentration_component = max(0.0, min(5.0, (1.0 - dominant_market_ratio) * 8.0))
    return round(trade_component + market_component + volume_component + repeated_component + timing_component + two_sided_component + concentration_component, 2)


def hhi_from_counts(counts: list[Any] | pd.Series) -> float:
    values = pd.to_numeric(pd.Series(counts, dtype="object"), errors="coerce").fillna(0.0)
    total = float(values.sum())
    if total <= 0:
        return 0.0
    shares = values / total
    return float((shares * shares).sum())


def repeated_size_ratio(sizes: pd.Series | list[Any]) -> float:
    values = pd.to_numeric(pd.Series(sizes, dtype="object"), errors="coerce").abs().dropna()
    if values.empty:
        return 0.0
    rounded = values.round(4)
    counts = rounded.value_counts(dropna=True)
    if counts.empty:
        return 0.0
    return float(counts.iloc[0] / len(rounded))


def short_wallet(value: Any, prefix: int = 6, suffix: int = 4) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= prefix + suffix + 1:
        return text
    return f"{text[:prefix]}…{text[-suffix:]}"


def _market_metadata_map(market_metadata: pd.DataFrame | None) -> dict[str, dict[str, Any]]:
    if market_metadata is None or market_metadata.empty or "condition_id" not in market_metadata.columns:
        return {}
    normalized = _normalize_market_like(market_metadata)
    result: dict[str, dict[str, Any]] = {}
    for _, row in normalized.iterrows():
        cid = str(row.get("condition_id") or "").strip()
        if cid and cid not in result:
            result[cid] = row.dropna().to_dict()
    return result


def _normalize_market_like(frame: pd.DataFrame | None) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame()
    df = frame.copy()
    renamed = []
    seen: dict[str, int] = {}
    for column in df.columns:
        base = _COLUMN_ALIASES.get(_to_snake(str(column)), _to_snake(str(column)))
        count = seen.get(base, 0)
        seen[base] = count + 1
        renamed.append(base if count == 0 else f"{base}_{count + 1}")
    df.columns = renamed
    return df


def _first_row(frame: pd.DataFrame, condition_id: str) -> dict[str, Any]:
    if frame.empty or "condition_id" not in frame.columns:
        return {}
    rows = frame[frame["condition_id"].astype(str) == str(condition_id)]
    if rows.empty:
        return {}
    return rows.iloc[0].dropna().to_dict()


def _first_value(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value is None:
            continue
        try:
            if pd.isna(value):
                continue
        except (TypeError, ValueError):
            pass
        if str(value).strip() != "":
            return value
    return ""


def _first_last_market_ts(group: pd.DataFrame) -> tuple[str, str]:
    if group.empty or "timestamp" not in group.columns:
        return "", ""
    timestamps = _sorted_timestamps(group["timestamp"])
    if timestamps.empty:
        return "", ""
    return _iso_or_empty(timestamps.iloc[0]), _iso_or_empty(timestamps.iloc[-1])


def _non_empty(frame: pd.DataFrame, column: str) -> list[str]:
    if frame is None or frame.empty or column not in frame.columns:
        return []
    return [str(value).strip() for value in frame[column].dropna().tolist() if str(value).strip()]


def _sorted_timestamps(values: pd.Series) -> pd.Series:
    series = pd.Series(values, dtype="object").dropna()
    if series.empty:
        return pd.Series(dtype="datetime64[ns, UTC]")
    numeric = pd.to_numeric(series, errors="coerce")
    numeric_ratio = float(numeric.notna().mean()) if len(numeric) else 0.0
    if numeric_ratio >= 0.80:
        median_abs = float(numeric.dropna().abs().median()) if numeric.notna().any() else 0.0
        # Polymarket public Data API trade timestamps are commonly Unix
        # seconds. Be explicit; otherwise pandas treats integers as
        # nanoseconds and the active-duration features become garbage.
        if 1_000_000_000 <= median_abs < 100_000_000_000:
            parsed = pd.to_datetime(numeric, errors="coerce", utc=True, unit="s").dropna()
        elif 1_000_000_000_000 <= median_abs < 100_000_000_000_000:
            parsed = pd.to_datetime(numeric, errors="coerce", utc=True, unit="ms").dropna()
        else:
            parsed = pd.to_datetime(numeric, errors="coerce", utc=True).dropna()
    else:
        try:
            parsed = pd.to_datetime(series.astype(str), errors="coerce", utc=True, format="mixed").dropna()
        except TypeError:  # pandas <2 fallback
            parsed = pd.to_datetime(series.astype(str), errors="coerce", utc=True).dropna()
    return parsed.sort_values().reset_index(drop=True)


def _iso_or_empty(value: Any) -> str:
    if pd.isna(value):
        return ""
    try:
        return pd.Timestamp(value).isoformat()
    except Exception:
        return str(value)


def _active_seconds(timestamps: pd.Series) -> float:
    if len(timestamps) < 2:
        return 0.0
    return max(0.0, float((timestamps.iloc[-1] - timestamps.iloc[0]).total_seconds()))


def _interarrival_stats(timestamps: pd.Series) -> tuple[float, float]:
    if len(timestamps) < 2:
        return math.nan, math.nan
    diffs = timestamps.diff().dropna().dt.total_seconds()
    if diffs.empty:
        return math.nan, math.nan
    median = float(diffs.median())
    mean = float(diffs.mean())
    std = float(diffs.std(ddof=0)) if len(diffs) > 1 else 0.0
    cv = _safe_div(std, mean) if mean > 0 else 0.0
    return median, cv


def _trades_per_hour(n_trades: int, active_seconds: float) -> float:
    if n_trades <= 0:
        return 0.0
    if active_seconds <= 0:
        return float(n_trades)
    return float(n_trades) / (active_seconds / 3600.0)


def _price_band_width(prices: pd.Series) -> float:
    clean = pd.to_numeric(prices, errors="coerce").dropna()
    if clean.empty:
        return math.nan
    return float(clean.max() - clean.min())


def _nunique(frame: pd.DataFrame, column: str) -> int:
    if frame.empty or column not in frame.columns:
        return 0
    clean = frame[column].fillna("").astype(str).str.strip()
    return int(clean[clean.ne("")].nunique())


def _safe_stat(series: pd.Series, stat: str, default: float = math.nan) -> float:
    clean = pd.to_numeric(series, errors="coerce").dropna()
    if clean.empty:
        return default
    if stat == "mean":
        return float(clean.mean())
    if stat == "median":
        return float(clean.median())
    if stat == "std":
        return float(clean.std(ddof=0)) if len(clean) > 1 else 0.0
    if stat == "min":
        return float(clean.min())
    if stat == "max":
        return float(clean.max())
    return default


def _safe_div(num: Any, denom: Any, default: float = math.nan) -> float:
    try:
        denom_f = float(denom)
        if denom_f == 0 or math.isnan(denom_f):
            return default
        out = float(num) / denom_f
        return out if math.isfinite(out) else default
    except Exception:
        return default


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(out) or math.isinf(out):
        return default
    return out


def _stable_number(value: Any, digits: int) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    if not math.isfinite(number):
        number = 0.0
    return f"{number:.{digits}f}"


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def _to_snake(value: str) -> str:
    import re

    stripped = value.strip()
    stripped = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stripped)
    stripped = re.sub(r"[^0-9a-zA-Z]+", "_", stripped)
    stripped = re.sub(r"_+", "_", stripped).strip("_").lower()
    return stripped
