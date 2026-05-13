"""Resolution clarity and risk scoring for research-only near-certain markets."""

from __future__ import annotations

import json
import re
from typing import Any

AMBIGUOUS_TERMS = [
    "substantially", "significant", "reported by", "announcement", "rumor", "credible",
    "will say", "will mention", "according to social media", "first reported", "appears", "may",
    "pending", "disputed",
]
OFFICIAL_SOURCE_TERMS = ["official", "resolution source", "source:", "according to", "will resolve", "settled", "noaa", "federal reserve", "bureau of labor statistics", "bls", "sec", "fifa", "uefa", "government"]
OBJECTIVE_TERMS = ["above", "below", "greater than", "less than", "at or above", "at or below", "by", "on", "before", "after", "%", "$", "number", "date"]
CATEGORY_RISK = {"sports": 8, "weather": 10, "crypto": 12, "economics": 14, "finance": 14, "politics": 20, "other": 18, "culture": 35, "entertainment": 35}


def score_resolution_risk(row: dict[str, Any]) -> dict[str, Any]:
    text = " ".join(str(row.get(k) or "") for k in ("question", "description", "rules", "slug", "tags", "category")).lower()
    price = float(row.get("best_ask") or row.get("executable_price") or 0.0)
    volume = float(row.get("volume") or row.get("total_volume") or 0.0)
    liquidity = float(row.get("liquidity") or 0.0)
    hours = row.get("hours_to_expiry")
    net = float(row.get("net_return_if_correct") or 0.0)

    price_score = _clamp((price - 0.95) / 0.05 * 100)
    volume_liquidity_score = _clamp(min(volume / 50_000.0, 1.0) * 50 + min(liquidity / 10_000.0, 1.0) * 50)
    if hours in (None, ""):
        time_score = 20.0
    else:
        h = float(hours)
        time_score = _clamp(100 - abs(h - 72) / 168 * 45)
        if h < 1:
            time_score = 10
    net_return_score = _clamp(net / 0.03 * 100)

    official_hits = [term for term in OFFICIAL_SOURCE_TERMS if term in text]
    objective_hits = [term for term in OBJECTIVE_TERMS if term in text]
    clarity = 35 + min(len(official_hits), 3) * 15 + min(len(objective_hits), 4) * 5
    if re.search(r"\b\d{4}\b|\b(january|february|march|april|may|june|july|august|september|october|november|december)\b", text):
        clarity += 10
    clarity_score = _clamp(clarity)

    wording_flags = [term for term in AMBIGUOUS_TERMS if term in text]
    wording_penalty = min(40, len(wording_flags) * 8)
    category = str(row.get("category") or "other").lower()
    category_penalty = CATEGORY_RISK.get(category, CATEGORY_RISK["other"])

    confidence = _clamp(
        price_score * 0.20
        + volume_liquidity_score * 0.18
        + time_score * 0.14
        + net_return_score * 0.18
        + clarity_score * 0.30
        - wording_penalty
        - category_penalty * 0.35
    )
    risk = _clamp(100 - confidence + wording_penalty * 0.5 + category_penalty * 0.25)
    risk_flags = []
    if wording_flags:
        risk_flags.append("AMBIGUOUS_WORDING")
    if not official_hits:
        risk_flags.append("NO_OFFICIAL_SOURCE_DETECTED")
    if clarity_score < 55:
        risk_flags.append("LOW_RESOLUTION_CLARITY")
    if hours in (None, ""):
        risk_flags.append("MISSING_EXPIRY")
    if category_penalty >= 20:
        risk_flags.append("HIGH_CATEGORY_RISK")

    if confidence >= 78 and risk <= 35:
        rec = "HIGH_CONFIDENCE_RESEARCH"
    elif confidence >= 55:
        rec = "REVIEW_MANUALLY"
    elif confidence >= 35:
        rec = "WATCH"
    else:
        rec = "REJECT"

    breakdown = {
        "price_score": round(price_score, 2),
        "volume_liquidity_score": round(volume_liquidity_score, 2),
        "time_score": round(time_score, 2),
        "net_return_score": round(net_return_score, 2),
        "resolution_clarity_score": round(clarity_score, 2),
        "wording_risk_penalty": wording_penalty,
        "category_risk_penalty": category_penalty,
    }
    return {
        "confidence_score": round(confidence, 2),
        "resolution_risk_score": round(risk, 2),
        "score_breakdown_json": json.dumps(breakdown, sort_keys=True),
        "risk_flags": ";".join(risk_flags),
        "recommendation": rec,
        "resolution_source_detected": ";".join(official_hits),
        "wording_risk_flags": ";".join(wording_flags),
    }


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(value)))
