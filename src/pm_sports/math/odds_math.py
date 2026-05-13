"""Odds conversion, de-vigging, and edge sizing helpers."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

EPSILON = 1e-12


def clamp_probability(p: float) -> float:
    if not math.isfinite(p):
        raise ValueError("Probability must be finite")
    return min(max(p, EPSILON), 1.0 - EPSILON)


def decimal_to_probability(decimal_odds: float) -> float:
    if decimal_odds <= 1.0:
        raise ValueError("Decimal odds must be greater than 1.0")
    return 1.0 / decimal_odds


def normalize_external_market_type(value: str) -> str:
    """Normalize accepted external odds market labels without losing semantics."""
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "1x2": "1x2",
        "three_way": "1x2",
        "threeway": "1x2",
        "3_way": "1x2",
        "two_way": "two_way",
        "twoway": "two_way",
        "2_way": "two_way",
        "moneyline": "two_way",
        "match_winner": "match_winner",
        "winner": "match_winner",
        "over_under": "over_under",
        "over/under": "over_under",
        "total": "over_under",
        "totals": "over_under",
        "spread": "spread",
        "handicap": "handicap",
        "asian_handicap": "handicap",
        "to_advance": "to_advance",
        "advance": "to_advance",
        "tournament_winner": "tournament_winner",
        "outright": "tournament_winner",
        "next_goal": "next_goal",
    }
    return aliases.get(text, text)


def probability_to_decimal(probability: float) -> float:
    return 1.0 / clamp_probability(probability)


def american_to_decimal(american_odds: float) -> float:
    if american_odds == 0:
        raise ValueError("American odds cannot be zero")
    if american_odds > 0:
        return 1.0 + american_odds / 100.0
    return 1.0 + 100.0 / abs(american_odds)


def decimal_to_american(decimal_odds: float) -> int:
    if decimal_odds < 1.0:
        raise ValueError("Decimal odds must be at least 1.0")
    if decimal_odds >= 2.0:
        return int(round((decimal_odds - 1.0) * 100.0))
    return int(round(-100.0 / (decimal_odds - 1.0)))


def american_to_probability(american_odds: float) -> float:
    return decimal_to_probability(american_to_decimal(american_odds))


def implied_probabilities(odds: Mapping[str, float] | Iterable[float], odds_format: str = "decimal"):
    """Convert odds to implied probabilities preserving mapping keys when present."""
    converter = {
        "decimal": decimal_to_probability,
        "american": american_to_probability,
        "probability": clamp_probability,
    }.get(odds_format)
    if converter is None:
        raise ValueError(f"Unsupported odds_format: {odds_format}")
    if isinstance(odds, Mapping):
        return {key: converter(value) for key, value in odds.items()}
    return [converter(value) for value in odds]


def overround(probabilities: Mapping[str, float] | Iterable[float]) -> float:
    values = probabilities.values() if isinstance(probabilities, Mapping) else probabilities
    return sum(values) - 1.0


def normalize_probabilities(probabilities: Mapping[str, float] | Iterable[float]):
    """Multiplicative normalization so probabilities sum to 1."""
    if isinstance(probabilities, Mapping):
        total = sum(probabilities.values())
        if total <= 0:
            raise ValueError("Probability total must be positive")
        return {key: value / total for key, value in probabilities.items()}
    values = list(probabilities)
    total = sum(values)
    if total <= 0:
        raise ValueError("Probability total must be positive")
    return [value / total for value in values]


def devig_multiplicative(odds: Mapping[str, float] | Iterable[float], odds_format: str = "decimal"):
    """Remove bookmaker vig by normalizing implied probabilities."""
    return normalize_probabilities(implied_probabilities(odds, odds_format=odds_format))


def external_odds_group_key(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """Stable bookmaker-scoped grouping key for one external market.

    The key deliberately includes bookmaker/source/provider fields so the same
    outcome appearing at two bookmakers is not treated as a duplicate.
    """
    market_type = normalize_external_market_type(str(row.get("market_type", "")))
    line = _norm_group_line(row.get("line")) if market_type == "over_under" else ""
    handicap = _norm_group_line(row.get("handicap")) if market_type in {"spread", "handicap"} else str(row.get("handicap", "")).strip().lower()
    return (
        normalize_event_name(str(row.get("normalized_event_name") or row.get("event_name") or "")),
        str(row.get("start_time") or "").strip(),
        str(row.get("sport", "")).strip().lower(),
        str(row.get("league", "")).strip().lower(),
        market_type,
        str(row.get("bookmaker_key") or row.get("group_bookmaker") or row.get("bookmaker") or "").strip().lower(),
        str(row.get("period", "")).strip().lower(),
        line,
        handicap,
        str(row.get("source") or row.get("provider") or "").strip().lower(),
    )


def external_group_id(row: Mapping[str, Any]) -> str:
    return "|".join(str(part) for part in external_odds_group_key(row))


def normalize_event_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _norm_group_line(value: Any) -> str:
    try:
        if value in (None, ""):
            return ""
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value or "").strip().lower()


def enrich_external_group_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    enriched = dict(row)
    enriched["market_type"] = normalize_external_market_type(str(enriched.get("market_type", "")))
    enriched["provider"] = str(enriched.get("provider") or enriched.get("source") or "").strip()
    enriched["provider_event_id"] = str(enriched.get("provider_event_id") or enriched.get("event_id_external") or "").strip()
    enriched["normalized_event_name"] = normalize_event_name(str(enriched.get("normalized_event_name") or enriched.get("event_name") or ""))
    enriched["group_bookmaker"] = str(enriched.get("group_bookmaker") or enriched.get("bookmaker_key") or enriched.get("bookmaker") or "").strip()
    enriched["group_market_type"] = enriched["market_type"]
    enriched["group_line"] = _norm_group_line(enriched.get("line")) if enriched["market_type"] == "over_under" else ""
    enriched["external_group_id"] = external_group_id(enriched)
    enriched.setdefault("group_valid", "")
    enriched.setdefault("group_warning", "")
    enriched.setdefault("devig_prob_by_bookmaker", "")
    enriched.setdefault("bookmaker_overround", "")
    enriched.setdefault("bookmaker_selected", "")
    enriched.setdefault("selection_reason", "")
    return enriched


def devig_external_odds_rows(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Add raw/devig implied probabilities to external odds CSV rows.

    Invalid groups are retained with warnings so local research reports can show
    what was rejected instead of crashing mid-run.
    """
    materialized = [dict(row) for row in rows]
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in materialized:
        row.update(enrich_external_group_fields(row))
        groups[external_odds_group_key(row)].append(row)

    output: list[dict[str, Any]] = []
    for group_rows in groups.values():
        warnings = _external_group_warnings(group_rows)
        raw_probs: list[float | None] = []
        invalid_odds = False
        for row in group_rows:
            try:
                odds = float(row.get("decimal_odds", ""))
                raw_probs.append(decimal_to_probability(odds))
            except (TypeError, ValueError):
                raw_probs.append(None)
                invalid_odds = True
        if invalid_odds and "invalid decimal_odds <= 1" not in warnings:
            warnings.append("invalid decimal_odds <= 1")
        valid_raw = [prob for prob in raw_probs if prob is not None]
        total_raw = sum(valid_raw)
        overround_value = total_raw - 1.0 if valid_raw else None
        valid_group = not warnings and len(valid_raw) == len(group_rows) and total_raw > 0

        for idx, row in enumerate(group_rows):
            raw_prob = raw_probs[idx]
            enriched = dict(row)
            enriched["implied_prob_raw"] = raw_prob
            enriched["implied_prob_devigged"] = (raw_prob / total_raw) if valid_group and raw_prob is not None else None
            enriched["devig_prob_by_bookmaker"] = enriched["implied_prob_devigged"]
            enriched["overround"] = overround_value
            enriched["bookmaker_overround"] = overround_value
            enriched["valid_market_group"] = valid_group
            enriched["group_valid"] = valid_group
            enriched["warning"] = "; ".join(warnings)
            enriched["group_warning"] = "; ".join(warnings)
            enriched.setdefault("bookmaker_selected", "")
            enriched.setdefault("selection_reason", "")
            output.append(enriched)
    return output


def _external_group_warnings(rows: list[Mapping[str, Any]]) -> list[str]:
    warnings: list[str] = []
    if not rows:
        return ["empty market group"]
    market_type = normalize_external_market_type(str(rows[0].get("market_type", "")))
    outcomes = [str(row.get("outcome", "")).strip().lower() for row in rows if str(row.get("outcome", "")).strip()]
    unique_outcomes = set(outcomes)
    if len(unique_outcomes) != len(outcomes):
        warnings.append("DUPLICATE_OUTCOME_WITHIN_BOOKMAKER_GROUP")
    if market_type == "1x2":
        if len(unique_outcomes) != 3 or "draw" not in unique_outcomes:
            warnings.append("MARKET_GROUP_INCOMPLETE: incomplete 1X2 market group")
    elif market_type in {"two_way", "over_under", "to_advance", "next_goal"}:
        if len(unique_outcomes) != 2:
            warnings.append(f"MARKET_GROUP_INCOMPLETE: incomplete {market_type} market group")
    elif market_type == "match_winner":
        if "draw" in unique_outcomes and len(unique_outcomes) != 3:
            warnings.append("MARKET_GROUP_INCOMPLETE: incomplete match_winner three-way market group")
        elif "draw" not in unique_outcomes and len(unique_outcomes) != 2:
            warnings.append("MARKET_GROUP_INCOMPLETE: incomplete match_winner two-way market group")
    elif market_type == "tournament_winner":
        if len(unique_outcomes) < 2:
            warnings.append("MARKET_GROUP_INCOMPLETE: incomplete tournament_winner market group")
    else:
        warnings.append(f"UNKNOWN_MARKET_TYPE:{market_type}")
    return warnings


def devig_power(odds: Mapping[str, float] | Iterable[float], odds_format: str = "decimal", *, tolerance: float = 1e-9):
    """Power-method de-vigging.

    Finds k such that sum(p_i ** k) == 1. When probabilities include vig, k > 1
    pulls larger implied probabilities down non-linearly.
    """
    probs = implied_probabilities(odds, odds_format=odds_format)
    is_mapping = isinstance(probs, Mapping)
    items = list(probs.items()) if is_mapping else list(enumerate(probs))
    raw_values = [clamp_probability(value) for _, value in items]
    low, high = 0.01, 10.0
    for _ in range(100):
        mid = (low + high) / 2.0
        total = sum(value**mid for value in raw_values)
        if abs(total - 1.0) <= tolerance:
            break
        if total > 1.0:
            low = mid
        else:
            high = mid
    adjusted = [value**mid for value in raw_values]
    normalized = normalize_probabilities(adjusted)
    if is_mapping:
        return {key: normalized[idx] for idx, (key, _) in enumerate(items)}
    return normalized


def expected_value(fair_probability: float, market_price: float, side: str = "BUY") -> float:
    """Return edge per $1 payout share for a prediction-market yes/no token."""
    fair = clamp_probability(fair_probability)
    if not 0 < market_price < 1:
        raise ValueError("Market price must be between 0 and 1")
    normalized_side = side.upper()
    if normalized_side == "BUY":
        return fair - market_price
    if normalized_side == "SELL":
        return market_price - fair
    raise ValueError("side must be BUY or SELL")


def kelly_fraction(fair_probability: float, market_price: float, *, fraction: float = 0.25) -> float:
    """Fractional Kelly for binary $1 payout token bought at market_price."""
    fair = clamp_probability(fair_probability)
    if not 0 < market_price < 1:
        raise ValueError("Market price must be between 0 and 1")
    b = (1.0 - market_price) / market_price
    full_kelly = (fair * (b + 1.0) - 1.0) / b
    return max(0.0, min(1.0, full_kelly * fraction))
