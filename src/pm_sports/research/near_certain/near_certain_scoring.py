"""Fee-aware return calculations for near-certain candidates."""

from __future__ import annotations

from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.research.near_certain.near_certain_filters import NearCertainConfig


def fee_rate_for_category(category: str | None, config: EffectiveConfig) -> tuple[float, str, str]:
    cat = (category or "").lower()
    if cat == "sports":
        return float(config.fees_sports_taker_fee_rate), "polymarket_binary_taker_fee_estimate", "config.fees.sports_taker_fee_rate"
    # Conservative default: use max configured taker fee if category is unclear/non-sports.
    rate = max(float(config.fees_default_taker_fee_rate), float(config.fees_sports_taker_fee_rate), 0.03)
    return rate, "conservative_binary_taker_fee_estimate", "max(config default/sports/0.03)"


def enrich_fee_aware_return(row: dict[str, Any], *, config: EffectiveConfig, nc_config: NearCertainConfig) -> dict[str, Any]:
    out = dict(row)
    price = float(out.get("best_ask") or out.get("executable_price") or 0.0)
    fee_rate, fee_model, fee_source = fee_rate_for_category(out.get("category"), config)
    estimated_fee = fee_rate * price * (1.0 - price)
    slippage = float(out.get("estimated_slippage_per_share") or nc_config.estimated_slippage_per_share or 0.0)
    gross = max(0.0, 1.0 - price)
    net = gross - estimated_fee - slippage
    hours = out.get("hours_to_expiry")
    days = float(hours) / 24.0 if hours not in (None, "") else None
    depth_top = float(out.get("depth_top") or 0.0)
    out.update(
        {
            "executable_price": price,
            "gross_return_if_correct": gross,
            "estimated_fee_per_share": estimated_fee,
            "estimated_fee": estimated_fee,
            "estimated_slippage_per_share": slippage,
            "net_return_if_correct": net,
            "net_return_bps": net * 10_000.0,
            "days_to_expiry": days,
            "net_return_per_day": (net / days) if days and days > 0 else None,
            "max_fill_notional_estimate": depth_top * price,
            "fee_rate_used": fee_rate,
            "fee_model_used": fee_model,
            "fee_rate_source": fee_source,
        }
    )
    return out
