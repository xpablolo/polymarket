"""Domain classification and breakdowns for near-certain diagnostics.

Research-only helpers: operate on already downloaded public rows and never call
trading/authenticated endpoints.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

DOMAINS = ["macro", "finance", "crypto", "weather", "politics", "sports", "culture", "legal", "other"]

DOMAIN_BREAKDOWN_COLUMNS = [
    "domain",
    "total_rows",
    "unique_markets",
    "official_candidates",
    "high_confidence",
    "review_manually",
    "watch",
    "rejected",
    "rejection_rate",
    "avg_best_ask",
    "avg_net_return_if_correct",
    "avg_net_return_per_day",
    "avg_confidence_score",
    "total_volume_24h",
    "total_liquidity",
    "top_rejection_reason",
    "top_rejection_count",
    "alpha_families",
]

_KEYWORDS: dict[str, list[str]] = {
    "macro": [
        "economics",
        "economic",
        "macro",
        "cpi",
        "inflation",
        "fed",
        "fomc",
        "interest rate",
        "rate cut",
        "gdp",
        "unemployment",
        "payroll",
        "jobs report",
        "treasury",
        "recession",
    ],
    "finance": [
        "finance",
        "stock",
        "stocks",
        "nasdaq",
        "s&p",
        "sp500",
        "dow",
        "earnings",
        "ipo",
        "bond",
        "yield",
        "oil",
        "gold",
    ],
    "crypto": [
        "crypto",
        "bitcoin",
        "btc",
        "ethereum",
        "eth",
        "solana",
        "xrp",
        "doge",
        "binance",
        "coinbase",
        "etf",
    ],
    "weather": [
        "weather",
        "hurricane",
        "temperature",
        "rain",
        "snow",
        "storm",
        "noaa",
        "landfall",
        "tornado",
        "wind",
    ],
    "politics": [
        "politics",
        "election",
        "president",
        "trump",
        "biden",
        "congress",
        "senate",
        "house",
        "governor",
        "primary",
        "minister",
        "parliament",
    ],
    "sports": [
        "sports",
        "sport",
        "football",
        "soccer",
        "nba",
        "nfl",
        "mlb",
        "nhl",
        "tennis",
        "ufc",
        "mma",
        "fifa",
        "uefa",
        "premier league",
        "laliga",
    ],
    "culture": [
        "culture",
        "entertainment",
        "movie",
        "oscars",
        "grammy",
        "music",
        "celebrity",
        "box office",
        "tv",
    ],
    "legal": [
        "legal",
        "court",
        "supreme court",
        "lawsuit",
        "trial",
        "indict",
        "verdict",
        "ruling",
        "judge",
        "sec lawsuit",
    ],
}

_CATEGORY_MAP = {
    "economics": "macro",
    "economic": "macro",
    "macro": "macro",
    "finance": "finance",
    "crypto": "crypto",
    "weather": "weather",
    "politics": "politics",
    "sports": "sports",
    "sport": "sports",
    "culture": "culture",
    "entertainment": "culture",
    "legal": "legal",
}


def classify_domain(row: dict[str, Any]) -> str:
    """Classify a row into a coarse research domain from category/tags/text."""
    category = str(row.get("category") or "").strip().lower()
    if category in _CATEGORY_MAP:
        return _CATEGORY_MAP[category]
    text = " ".join(
        str(row.get(key) or "")
        for key in ("category", "tags", "question", "description", "rules", "slug")
    ).lower()
    for domain in DOMAINS:
        if domain == "other":
            continue
        if any(word in text for word in _KEYWORDS.get(domain, [])):
            return domain
    return "other"


def build_domain_breakdown(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        buckets[classify_domain(row)].append(row)

    output: list[dict[str, Any]] = []
    for domain in DOMAINS:
        domain_rows = buckets.get(domain, [])
        rejection_counts = Counter(
            str(r.get("rejection_reason") or r.get("filter_reason") or "")
            for r in domain_rows
            if str(r.get("filter_reason") or "") != "PASS"
        )
        alpha_counts = Counter(str(r.get("alpha_family") or "UNKNOWN") for r in domain_rows)
        total = len(domain_rows)
        rejected = sum(1 for r in domain_rows if str(r.get("filter_reason") or "") != "PASS")
        top_reason, top_count = rejection_counts.most_common(1)[0] if rejection_counts else ("", 0)
        output.append(
            {
                "domain": domain,
                "total_rows": total,
                "unique_markets": len({str(r.get("market_id") or "") for r in domain_rows if str(r.get("market_id") or "")}),
                "official_candidates": sum(1 for r in domain_rows if str(r.get("filter_reason") or "") == "PASS"),
                "high_confidence": sum(1 for r in domain_rows if str(r.get("recommendation") or "") == "HIGH_CONFIDENCE_RESEARCH"),
                "review_manually": sum(1 for r in domain_rows if str(r.get("recommendation") or "") == "REVIEW_MANUALLY"),
                "watch": sum(1 for r in domain_rows if str(r.get("recommendation") or "") == "WATCH"),
                "rejected": rejected,
                "rejection_rate": round(rejected / total, 6) if total else 0.0,
                "avg_best_ask": _avg(_num(r.get("best_ask")) for r in domain_rows),
                "avg_net_return_if_correct": _avg(_num(r.get("net_return_if_correct")) for r in domain_rows),
                "avg_net_return_per_day": _avg(_num(r.get("net_return_per_day")) for r in domain_rows),
                "avg_confidence_score": _avg(_num(r.get("confidence_score")) for r in domain_rows),
                "total_volume_24h": round(sum(_num(r.get("volume_24h")) or 0.0 for r in domain_rows), 6),
                "total_liquidity": round(sum(_num(r.get("liquidity")) or 0.0 for r in domain_rows), 6),
                "top_rejection_reason": top_reason,
                "top_rejection_count": top_count,
                "alpha_families": ";".join(f"{name}:{count}" for name, count in alpha_counts.most_common()),
            }
        )
    return output


def write_domain_breakdown_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=DOMAIN_BREAKDOWN_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _num(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except Exception:
        return None


def _avg(values: Any) -> float | None:
    nums = [v for v in values if v is not None]
    return round(sum(nums) / len(nums), 6) if nums else None
