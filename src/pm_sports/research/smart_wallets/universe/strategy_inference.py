"""Transparent descriptive strategy inference for universe-scale wallet flow.

The labels in this module are heuristic descriptions of wallet-level flow. They
are not proof of bot/person identity, not proof of coordinated behavior, and not
proof of tradable alpha. No model is trained here; every decision is a small,
auditable rule intended for research triage.
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd

MARKET_MAKER_LIKE = "MARKET_MAKER_LIKE"
SYSTEMATIC_TAKER_CANDIDATE = "SYSTEMATIC_TAKER_CANDIDATE"
DIRECTIONAL_HOLDER = "DIRECTIONAL_HOLDER"
MICRO_SCALPER_LIKE = "MICRO_SCALPER_LIKE"
BURST_TRADER = "BURST_TRADER"
NEWS_REACTION_CANDIDATE = "NEWS_REACTION_CANDIDATE"
NOISY_ACTIVE = "NOISY_ACTIVE"
LOW_SAMPLE = "LOW_SAMPLE"
UNKNOWN = "UNKNOWN"

CLASSIFICATIONS = {
    MARKET_MAKER_LIKE,
    SYSTEMATIC_TAKER_CANDIDATE,
    DIRECTIONAL_HOLDER,
    MICRO_SCALPER_LIKE,
    BURST_TRADER,
    NEWS_REACTION_CANDIDATE,
    NOISY_ACTIVE,
    LOW_SAMPLE,
    UNKNOWN,
}

CONFIDENCE_LOW = "low"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_HIGH = "high"

LOW_SAMPLE_TRADES = 5


def infer_wallet_strategy(features: dict[str, Any] | pd.Series, trades: pd.DataFrame | None = None) -> dict[str, str]:
    """Infer a descriptive wallet-level flow classification.

    Parameters
    ----------
    features:
        Wallet-level features from ``aggregation.build_wallet_features`` or a
        compatible mapping. Missing fields are treated conservatively.
    trades:
        Optional raw trade rows for the same wallet. They are used only for
        secondary checks; all logic remains transparent heuristics.

    Returns
    -------
    dict
        ``classification``, ``reason_short``, ``reason_long``, ``confidence``,
        and ``next_research_action``.
    """
    row = _as_dict(features)
    n_trades = int(_number(_first(row, "total_trades", "n_trades"), 0))
    n_markets = int(_number(_first(row, "n_markets_seen", "n_markets"), 0))
    gross = _number(_first(row, "total_gross_volume", "gross_volume"), 0.0)
    repeated = _ratio(_first(row, "repeated_size_ratio", "max_repeated_size_ratio", "avg_repeated_size_ratio"))
    side_dom = _ratio(_first(row, "dominant_side_ratio"), 0.0)
    side_balance = _number(_first(row, "buy_sell_balance", "avg_buy_sell_balance"), 0.0)
    hhi = _ratio(_first(row, "market_concentration_hhi"), 1.0)
    dominant_market_ratio = _ratio(_first(row, "dominant_market_trade_ratio", "dominant_market_gross_volume_ratio"), 1.0)
    interarrival_cv = _number(_first(row, "interarrival_cv", "avg_interarrival_cv"), math.nan)
    median_interarrival = _number(_first(row, "median_interarrival_seconds"), math.nan)
    active_seconds = _number(_first(row, "active_duration_seconds"), 0.0)
    trades_per_hour = _number(_first(row, "trades_per_hour"), 0.0)
    avg_size = _number(_first(row, "avg_trade_size"), math.nan)
    price_band_width = _number(_first(row, "price_band_width"), math.nan)
    unique_price_levels = int(_number(_first(row, "unique_price_levels"), 0))
    buy_trades = int(_number(_first(row, "buy_trades"), 0))
    sell_trades = int(_number(_first(row, "sell_trades"), 0))

    # If callers passed raw trades but a thin feature row, enrich only the
    # fields needed for classification. This keeps the public API convenient in
    # tests and notebooks without making this module stateful.
    if trades is not None and not trades.empty:
        wallet_trades = trades.copy()
        if "proxy_wallet" in wallet_trades.columns and row.get("proxy_wallet"):
            wallet_trades = wallet_trades[wallet_trades["proxy_wallet"].astype(str) == str(row.get("proxy_wallet"))]
        if n_trades <= 0:
            n_trades = len(wallet_trades)
        if buy_trades <= 0 and sell_trades <= 0 and "side" in wallet_trades.columns:
            side = wallet_trades["side"].fillna("").astype(str).str.upper()
            buy_trades = int(side.eq("BUY").sum())
            sell_trades = int(side.eq("SELL").sum())
            if n_trades > 0:
                side_dom = max(buy_trades, sell_trades) / n_trades
                side_balance = (buy_trades - sell_trades) / n_trades

    if n_trades < LOW_SAMPLE_TRADES:
        return _result(
            LOW_SAMPLE,
            "low sample wallet-level flow",
            f"Only {n_trades} observed trades; that is below the {LOW_SAMPLE_TRADES}-trade minimum for descriptive strategy inference.",
            CONFIDENCE_HIGH if n_trades <= 2 else CONFIDENCE_MEDIUM,
            "Collect more public trade rows or keep this wallet in a low-sample bucket; do not infer identity or tradable alpha.",
        )

    balanced_sides = buy_trades > 0 and sell_trades > 0 and side_dom <= 0.68
    one_sided = side_dom >= 0.85 or abs(side_balance) >= 0.70
    regular_timing = _finite(interarrival_cv) and interarrival_cv <= 0.75 and _finite(median_interarrival) and median_interarrival > 0
    very_regular_timing = _finite(interarrival_cv) and interarrival_cv <= 0.45 and _finite(median_interarrival) and median_interarrival > 0
    concentrated_one_market = dominant_market_ratio >= 0.82 or hhi >= 0.72
    multi_market = n_markets >= 2
    broad_multi_market = n_markets >= 5 and not concentrated_one_market
    narrow_price_band = _finite(price_band_width) and price_band_width <= 0.12
    wide_price_band = _finite(price_band_width) and price_band_width >= 0.35
    small_ticket = _finite(avg_size) and avg_size <= 25.0
    burst_window = active_seconds > 0 and active_seconds <= 2 * 3600 and n_trades >= 10
    burst_rate = trades_per_hour >= 25 or (_finite(median_interarrival) and median_interarrival <= 75 and n_trades >= 10)
    repeated_flow = repeated >= 0.45
    strong_repeated_flow = repeated >= 0.65

    if n_trades >= 50 and balanced_sides and (narrow_price_band or unique_price_levels >= 8) and (regular_timing or repeated_flow):
        confidence = CONFIDENCE_HIGH if n_trades >= 100 and (very_regular_timing or strong_repeated_flow) else CONFIDENCE_MEDIUM
        return _result(
            MARKET_MAKER_LIKE,
            "balanced two-sided recurring flow",
            "Observed wallet-level flow is two-sided, active, and recurring across price/size/timing features. This is market-maker-like behavior descriptively, not proof of bot identity.",
            confidence,
            "Review per-market order-book context and prospective BBO snapshots before any markout claims; keep this as descriptive wallet-level flow.",
        )

    if n_trades >= 40 and balanced_sides and small_ticket and (burst_rate or narrow_price_band):
        confidence = CONFIDENCE_MEDIUM if n_trades < 100 else CONFIDENCE_HIGH
        return _result(
            MICRO_SCALPER_LIKE,
            "many small balanced trades",
            "Observed flow has many relatively small two-sided trades with tight price-band or fast cadence. This is micro-scalper-like descriptive flow, not an execution or alpha claim.",
            confidence,
            "Add prospective BBO capture and delay/slippage controls before interpreting markouts.",
        )

    if n_trades >= 25 and (repeated_flow or regular_timing) and (multi_market or not concentrated_one_market):
        confidence = CONFIDENCE_HIGH if n_trades >= 100 and broad_multi_market and (strong_repeated_flow or very_regular_timing) else CONFIDENCE_MEDIUM
        return _result(
            SYSTEMATIC_TAKER_CANDIDATE,
            "repeated size/timing systematic pattern",
            "Observed wallet-level flow has repeated sizing and/or regular timing with enough activity to be a candidate systematic wallet. This is descriptive strategy inference only.",
            confidence,
            "Manually inspect event context, stale/duplicate rows, and prospective BBO markouts; do not treat this as tradable alpha.",
        )

    if burst_window and burst_rate:
        confidence = CONFIDENCE_MEDIUM if n_trades >= 25 else CONFIDENCE_LOW
        return _result(
            BURST_TRADER,
            "clustered burst of wallet-level trades",
            "Observed trades are concentrated in a short time window with high cadence. This can happen around market updates/news but is not proof of automation or alpha.",
            confidence,
            "Compare timestamps with market/news timeline and control wallets; check if the burst is one-market only.",
        )

    if n_trades >= 5 and one_sided and active_seconds >= 6 * 3600 and (unique_price_levels <= 5 or sell_trades == 0 or buy_trades == 0):
        confidence = CONFIDENCE_MEDIUM if n_trades >= 15 else CONFIDENCE_LOW
        return _result(
            DIRECTIONAL_HOLDER,
            "one-sided directional holding flow",
            "Observed wallet-level flow is dominated by one side over a longer window with limited churn. This is directional-holder descriptive flow, not identity attribution.",
            confidence,
            "Inspect position lifecycle and realized/unrealized exposure; avoid alpha claims without forward markouts and controls.",
        )

    if n_trades >= 8 and one_sided and (wide_price_band or burst_window):
        confidence = CONFIDENCE_LOW if n_trades < 25 else CONFIDENCE_MEDIUM
        return _result(
            NEWS_REACTION_CANDIDATE,
            "one-sided fast reaction-like flow",
            "Observed flow is one-sided and clustered and/or spans a wide price band. It may be reaction-like, but this is not proof of news awareness or tradable alpha.",
            confidence,
            "Line up trade times with public event timeline and BBO snapshots; require controls before stronger claims.",
        )

    if n_trades >= 20:
        return _result(
            NOISY_ACTIVE,
            "active flow without clear systematic descriptor",
            "The wallet has enough observed trades to be active, but the transparent heuristics do not isolate a clear descriptive execution pattern.",
            CONFIDENCE_LOW,
            "Keep in the active baseline/control group and inspect market concentration before promotion.",
        )

    return _result(
        UNKNOWN,
        "insufficient pattern clarity",
        "The sample is above the minimum but too mixed or thin for the current transparent heuristic labels.",
        CONFIDENCE_LOW,
        "Collect more bounded public data and compare against control wallets.",
    )


def _result(classification: str, reason_short: str, reason_long: str, confidence: str, next_action: str) -> dict[str, str]:
    return {
        "classification": classification,
        "reason_short": reason_short,
        "reason_long": reason_long,
        "confidence": confidence,
        "next_research_action": next_action,
    }


def _as_dict(value: dict[str, Any] | pd.Series) -> dict[str, Any]:
    if isinstance(value, pd.Series):
        return value.to_dict()
    return dict(value or {})


def _first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row:
            value = row.get(key)
            try:
                if pd.isna(value):
                    continue
            except (TypeError, ValueError):
                pass
            if value not in (None, ""):
                return value
    return None


def _number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return number


def _ratio(value: Any, default: float = 0.0) -> float:
    return max(0.0, min(1.0, _number(value, default)))


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
