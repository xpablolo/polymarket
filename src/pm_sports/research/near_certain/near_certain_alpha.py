"""Alpha-family labelling for near-certain research diagnostics.

These labels are diagnostic only. They do not place trades and do not promote a
row into the official candidate set; the official filter decision remains the
near-certain scanner's `filter_reason == PASS` result.
"""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from pm_sports.research.near_certain.near_certain_filters import NearCertainConfig

ALPHA_FAMILIES = [
    "HIGH_PRICE_NEAR_CERTAIN",
    "LOW_PRICE_COMPLEMENT_NEAR_CERTAIN",
    "RESOLUTION_DELAY",
    "EXPIRY_MISSING_REVIEW",
    "PRICE_LADDER_ANOMALY",
    "DATE_LADDER_ANOMALY",
    "THRESHOLD_LADDER_ANOMALY",
    "LOW_DEPTH_WATCH",
    "HIGH_VOLUME_STALE_PRICE",
    "UNKNOWN",
]

ALPHA_FAMILY_SUMMARY_COLUMNS = [
    "alpha_family",
    "total_count",
    "official_candidates",
    "watch_only",
    "review_manually",
    "high_confidence",
    "rejected",
    "first_seen_iteration",
    "last_seen_iteration",
    "avg_best_ask",
    "avg_net_return_if_correct",
    "avg_confidence_score",
    "top_rejection_reason",
    "top_rejection_count",
    "recommended_action",
]

_MANUAL_REVIEW_FAMILIES = {"RESOLUTION_DELAY", "EXPIRY_MISSING_REVIEW", "PRICE_LADDER_ANOMALY", "DATE_LADDER_ANOMALY", "THRESHOLD_LADDER_ANOMALY"}
_WATCH_FAMILIES = {"LOW_DEPTH_WATCH", "HIGH_VOLUME_STALE_PRICE"}


def assign_alpha_families(rows: list[dict[str, Any]], cfg: NearCertainConfig) -> None:
    """Mutate rows with conservative alpha-family diagnostics."""
    by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_market[str(row.get("market_id") or "")].append(row)

    for row in rows:
        family = _classify_row(row, by_market.get(str(row.get("market_id") or ""), []), cfg)
        row["alpha_family"] = family
        row["alpha_family_recommended_action"] = recommended_action_for_family(family)
        if family in _MANUAL_REVIEW_FAMILIES and str(row.get("filter_reason") or "") != "PASS":
            row["recommendation"] = "REVIEW_MANUALLY"
        elif family in _WATCH_FAMILIES and str(row.get("filter_reason") or "") != "PASS":
            row["recommendation"] = "WATCH"


def recommended_action_for_family(family: str) -> str:
    if family in _MANUAL_REVIEW_FAMILIES:
        return "REVIEW_MANUALLY"
    if family in _WATCH_FAMILIES:
        return "WATCH_ONLY"
    if family in {"HIGH_PRICE_NEAR_CERTAIN", "LOW_PRICE_COMPLEMENT_NEAR_CERTAIN"}:
        return "OFFICIAL_FILTER_DECIDES"
    return "RESEARCH_ONLY"


def build_alpha_family_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        buckets[str(row.get("alpha_family") or "UNKNOWN")].append(row)

    output: list[dict[str, Any]] = []
    for family in ALPHA_FAMILIES:
        family_rows = buckets.get(family, [])
        rejection_counts = Counter(
            str(r.get("rejection_reason") or r.get("filter_reason") or "")
            for r in family_rows
            if str(r.get("filter_reason") or "") != "PASS"
        )
        top_reason, top_count = rejection_counts.most_common(1)[0] if rejection_counts else ("", 0)
        iterations = [_int_or_none(r.get("iteration")) for r in family_rows]
        iterations = [i for i in iterations if i is not None]
        output.append(
            {
                "alpha_family": family,
                "total_count": len(family_rows),
                "official_candidates": sum(1 for r in family_rows if str(r.get("filter_reason") or "") == "PASS"),
                "watch_only": sum(1 for r in family_rows if recommended_action_for_family(str(r.get("alpha_family") or family)) == "WATCH_ONLY"),
                "review_manually": sum(1 for r in family_rows if str(r.get("recommendation") or "") == "REVIEW_MANUALLY" or recommended_action_for_family(str(r.get("alpha_family") or family)) == "REVIEW_MANUALLY"),
                "high_confidence": sum(1 for r in family_rows if str(r.get("recommendation") or "") == "HIGH_CONFIDENCE_RESEARCH"),
                "rejected": sum(1 for r in family_rows if str(r.get("filter_reason") or "") != "PASS"),
                "first_seen_iteration": min(iterations) if iterations else None,
                "last_seen_iteration": max(iterations) if iterations else None,
                "avg_best_ask": _avg(_num(r.get("best_ask")) for r in family_rows),
                "avg_net_return_if_correct": _avg(_num(r.get("net_return_if_correct")) for r in family_rows),
                "avg_confidence_score": _avg(_num(r.get("confidence_score")) for r in family_rows),
                "top_rejection_reason": top_reason,
                "top_rejection_count": top_count,
                "recommended_action": recommended_action_for_family(family),
            }
        )
    return output


def write_alpha_family_summary_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=ALPHA_FAMILY_SUMMARY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def why_rejected_detail(row: dict[str, Any], cfg: NearCertainConfig) -> str:
    reason = str(row.get("rejection_reason") or row.get("filter_reason") or "")
    if reason == "PRICE_BELOW_MIN":
        return f"best_ask={_fmt(row.get('best_ask'))} below min_price={cfg.min_price}"
    if reason == "PRICE_ABOVE_MAX":
        return f"best_ask={_fmt(row.get('best_ask'))} above max_price={cfg.max_price}"
    if reason == "SPREAD_TOO_WIDE":
        return f"spread={_fmt(row.get('spread'))} above max_spread={cfg.max_spread}"
    if reason == "DEPTH_TOO_LOW":
        return f"depth_top={_fmt(row.get('depth_top'))} below min_depth_top={cfg.min_depth_top}"
    if reason == "VOLUME_24H_TOO_LOW":
        return f"volume_24h={_fmt(row.get('volume_24h'))} below min_volume_24h={cfg.min_volume_24h}"
    if reason == "TOTAL_VOLUME_TOO_LOW":
        return f"volume={_fmt(row.get('volume') or row.get('total_volume'))} below min_total_volume={cfg.min_total_volume}"
    if reason == "LIQUIDITY_TOO_LOW":
        return f"liquidity={_fmt(row.get('liquidity'))} below min_liquidity={cfg.min_liquidity}"
    if reason == "EXPIRY_MISSING_REVIEW":
        return "end_time/hours_to_expiry missing; manual review required before any research conclusion"
    if reason == "EXPIRY_MISSING_REJECT":
        return "end_time/hours_to_expiry missing and config rejects missing expiry"
    if reason == "EXPIRY_TOO_SOON":
        return f"hours_to_expiry={_fmt(row.get('hours_to_expiry'))} below min_hours_to_expiry={cfg.min_hours_to_expiry}"
    if reason == "EXPIRY_TOO_FAR":
        return f"hours_to_expiry={_fmt(row.get('hours_to_expiry'))} above max_days_to_expiry={cfg.max_days_to_expiry}d"
    if reason == "NET_RETURN_BELOW_MIN":
        return f"net_return_if_correct={_fmt(row.get('net_return_if_correct'))} below min_net_return={cfg.min_net_return}"
    if reason == "CATEGORY_NOT_INCLUDED":
        return f"category={row.get('category')} not in include_categories"
    if reason == "CATEGORY_EXCLUDED":
        return f"category={row.get('category')} in exclude_categories"
    if reason == "NO_BEST_ASK":
        return "no executable best_ask found in public CLOB book"
    return reason or "UNKNOWN"


def _classify_row(row: dict[str, Any], market_rows: list[dict[str, Any]], cfg: NearCertainConfig) -> str:
    ask = _num(row.get("best_ask"))
    depth = _num(row.get("depth_top")) or 0.0
    hours = _num(row.get("hours_to_expiry"))
    volume = _num(row.get("volume") or row.get("total_volume")) or 0.0
    volume_24h = _num(row.get("volume_24h")) or 0.0
    liquidity = _num(row.get("liquidity")) or 0.0
    active = _bool(row.get("active"), True)
    closed = _bool(row.get("closed"), False)
    near_price = ask is not None and ask >= max(0.90, cfg.min_price - 0.02) and ask <= max(cfg.max_price, 0.999)

    if active and not closed and hours is not None and hours <= max(1.0, cfg.min_hours_to_expiry):
        return "RESOLUTION_DELAY"
    if hours is None and near_price and _high_attention_liquidity(volume, volume_24h, liquidity, cfg) and _has_clear_source_or_date(row):
        return "EXPIRY_MISSING_REVIEW"
    if near_price and depth < cfg.min_depth_top and _high_attention_liquidity(volume, volume_24h, liquidity, cfg):
        return "LOW_DEPTH_WATCH"
    if _is_low_price_complement_no(row, market_rows, cfg):
        return "LOW_PRICE_COMPLEMENT_NEAR_CERTAIN"
    if ask is not None and cfg.min_price <= ask <= cfg.max_price:
        return "HIGH_PRICE_NEAR_CERTAIN"
    return "UNKNOWN"


def _is_low_price_complement_no(row: dict[str, Any], market_rows: list[dict[str, Any]], cfg: NearCertainConfig) -> bool:
    ask = _num(row.get("best_ask"))
    if ask is None or not (cfg.min_price <= ask <= cfg.max_price):
        return False
    if str(row.get("outcome") or "").strip().lower() != "no":
        return False
    token_id = str(row.get("token_id") or "")
    low_cutoff = max(0.001, min(0.10, 1.0 - cfg.min_price + 0.01))
    for other in market_rows:
        if str(other.get("token_id") or "") == token_id:
            continue
        if str(other.get("outcome") or "").strip().lower() != "yes":
            continue
        # Conservative: require an actual book value on the complement token.
        comp_ask = _num(other.get("best_ask"))
        comp_bid = _num(other.get("best_bid"))
        if comp_ask is not None or comp_bid is not None:
            comp_price = comp_ask if comp_ask is not None else comp_bid
            if comp_price is not None and comp_price <= low_cutoff:
                row["complement_token_id"] = other.get("token_id")
                row["complement_outcome"] = other.get("outcome")
                row["complement_best_ask"] = other.get("best_ask")
                row["complement_best_bid"] = other.get("best_bid")
                return True
    return False


def _high_attention_liquidity(volume: float, volume_24h: float, liquidity: float, cfg: NearCertainConfig) -> bool:
    return volume >= cfg.min_total_volume or volume_24h >= max(cfg.min_volume_24h, cfg.min_total_volume * 0.1) or liquidity >= cfg.min_liquidity


def _has_clear_source_or_date(row: dict[str, Any]) -> bool:
    text = " ".join(str(row.get(key) or "") for key in ("question", "description", "rules", "slug", "tags")).lower()
    has_source = any(term in text for term in ("official", "source", "according to", "noaa", "bls", "bureau of labor statistics", "federal reserve", "sec", "resolve", "resolution"))
    has_date = bool(re.search(r"\b\d{4}\b|\b(january|february|march|april|may|june|july|august|september|october|november|december)\b|\b\d{1,2}/\d{1,2}\b", text))
    return has_source and has_date


def _bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _num(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except Exception:
        return None


def _int_or_none(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        return int(value)
    except Exception:
        return None


def _avg(values: Any) -> float | None:
    nums = [v for v in values if v is not None]
    return round(sum(nums) / len(nums), 6) if nums else None


def _fmt(value: Any) -> str:
    n = _num(value)
    return "" if n is None else f"{n:.6g}"
