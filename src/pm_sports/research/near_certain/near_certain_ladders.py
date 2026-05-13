"""Conservative ladder-anomaly diagnostics for near-certain research.

The heuristics only inspect already collected public rows. They are intentionally
conservative and emit REVIEW_MANUALLY rows instead of trading decisions.
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from pm_sports.research.near_certain.near_certain_domains import classify_domain

LADDER_ANOMALY_COLUMNS = [
    "run_id",
    "iteration",
    "timestamp",
    "alpha_family",
    "anomaly_type",
    "recommended_action",
    "domain",
    "ladder_key",
    "market_id",
    "token_id",
    "question",
    "outcome",
    "category",
    "tags",
    "best_bid",
    "best_ask",
    "spread",
    "depth_top",
    "volume_24h",
    "liquidity",
    "end_time",
    "hours_to_expiry",
    "threshold_value",
    "threshold_direction",
    "date_value",
    "comparison_market_id",
    "comparison_token_id",
    "comparison_question",
    "comparison_best_ask",
    "expected_relation",
    "observed_relation",
    "why_flagged",
]

_THRESHOLD_RE = re.compile(
    r"\b(?P<direction>above|over|greater than|more than|at least|exceed(?:s|ed)?|below|under|less than|at most)\s+\$?(?P<number>\d[\d,]*(?:\.\d+)?)(?P<suffix>k|m|b|%| percent)?",
    re.IGNORECASE,
)
_MONTH_RE = re.compile(
    r"\b(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(?P<day>\d{1,2})(?:,?\s*(?P<year>20\d{2}))?\b",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
_DOMAINS_WITH_LADDERS = {"crypto", "macro", "finance", "weather"}
_PRICE_TOLERANCE = 0.02
_DUPLICATE_PRICE_TOLERANCE = 0.10

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def find_ladder_anomalies(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enriched = [_extract_ladder_features(row) for row in rows]
    enriched = [item for item in enriched if item is not None]
    anomalies: list[dict[str, Any]] = []
    anomalies.extend(_threshold_anomalies(enriched))
    anomalies.extend(_date_anomalies(enriched))
    anomalies.extend(_duplicate_price_anomalies(enriched))
    # De-dupe identical comparison rows while preserving deterministic order.
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[dict[str, Any]] = []
    for anomaly in anomalies:
        key = (
            str(anomaly.get("alpha_family") or ""),
            str(anomaly.get("token_id") or ""),
            str(anomaly.get("comparison_token_id") or ""),
            str(anomaly.get("why_flagged") or ""),
        )
        if key not in seen:
            seen.add(key)
            unique.append(anomaly)
    return unique


def write_ladder_anomalies_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LADDER_ANOMALY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _extract_ladder_features(row: dict[str, Any]) -> dict[str, Any] | None:
    domain = classify_domain(row)
    if domain not in _DOMAINS_WITH_LADDERS:
        return None
    question = str(row.get("question") or "")
    ask = _num(row.get("best_ask"))
    if not question or ask is None:
        return None
    threshold = _parse_threshold(question)
    date_value = _parse_date_key(question)
    if not threshold and not date_value:
        return None
    clean = _normalize_ladder_key(question, threshold, date_value)
    return {"row": row, "domain": domain, "ask": ask, "threshold": threshold, "date_value": date_value, "ladder_key": clean}


def _threshold_anomalies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        threshold = item.get("threshold")
        if not threshold:
            continue
        row = item["row"]
        groups[(item["domain"], item["ladder_key"], str(row.get("outcome") or ""), threshold["direction"])].append(item)

    anomalies: list[dict[str, Any]] = []
    for (_domain, _key, outcome, direction), group in groups.items():
        if len(group) < 2:
            continue
        is_no = str(outcome).strip().lower() == "no"
        ordered = sorted(group, key=lambda item: float(item["threshold"]["value"]))
        for prev, cur in zip(ordered, ordered[1:]):
            prev_price = float(prev["ask"])
            cur_price = float(cur["ask"])
            if direction == "above":
                if is_no:
                    violates = cur_price + _PRICE_TOLERANCE < prev_price
                    expected = "higher above-threshold cutoff should not have materially lower NO ask"
                    observed = f"NO threshold {cur['threshold']['value']} ask {cur_price:.4f} < threshold {prev['threshold']['value']} ask {prev_price:.4f}"
                else:
                    violates = cur_price > prev_price + _PRICE_TOLERANCE
                    expected = "higher above-threshold cutoff should not have materially higher YES/selected-outcome ask"
                    observed = f"threshold {cur['threshold']['value']} ask {cur_price:.4f} > threshold {prev['threshold']['value']} ask {prev_price:.4f}"
            else:
                if is_no:
                    violates = cur_price > prev_price + _PRICE_TOLERANCE
                    expected = "higher below-threshold cutoff should not have materially higher NO ask"
                    observed = f"NO threshold {cur['threshold']['value']} ask {cur_price:.4f} > threshold {prev['threshold']['value']} ask {prev_price:.4f}"
                else:
                    violates = cur_price + _PRICE_TOLERANCE < prev_price
                    expected = "higher below-threshold cutoff should not have materially lower YES/selected-outcome ask"
                    observed = f"threshold {cur['threshold']['value']} ask {cur_price:.4f} < threshold {prev['threshold']['value']} ask {prev_price:.4f}"
            if violates:
                anomalies.append(_anomaly_row(cur, prev, "THRESHOLD_LADDER_ANOMALY", expected, observed, "threshold ladder violates conservative monotonic price ordering"))
    return anomalies


def _date_anomalies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        if not item.get("date_value"):
            continue
        row = item["row"]
        direction = item.get("threshold", {}).get("direction", "date") if isinstance(item.get("threshold"), dict) else "date"
        groups[(item["domain"], item["ladder_key"], str(row.get("outcome") or ""), direction)].append(item)

    anomalies: list[dict[str, Any]] = []
    for (_domain, _key, outcome, _direction), group in groups.items():
        if len(group) < 2:
            continue
        is_no = str(outcome).strip().lower() == "no"
        ordered = sorted(group, key=lambda item: str(item["date_value"]))
        for prev, cur in zip(ordered, ordered[1:]):
            prev_price = float(prev["ask"])
            cur_price = float(cur["ask"])
            # For "by/before" style dates, later dates should usually be no harder. We only flag large inversions.
            lower_text = str(cur["row"].get("question") or "").lower()
            if any(word in lower_text for word in (" by ", " before ", " on or before ")):
                if is_no:
                    violates = cur_price > prev_price + _PRICE_TOLERANCE
                    expected = "later by/before date should not have materially higher NO ask"
                    observed = f"NO date {cur['date_value']} ask {cur_price:.4f} > date {prev['date_value']} ask {prev_price:.4f}"
                else:
                    violates = cur_price + _PRICE_TOLERANCE < prev_price
                    expected = "later by/before date should not have materially lower YES/selected-outcome ask"
                    observed = f"date {cur['date_value']} ask {cur_price:.4f} < date {prev['date_value']} ask {prev_price:.4f}"
            else:
                continue
            if violates:
                anomalies.append(_anomaly_row(cur, prev, "DATE_LADDER_ANOMALY", expected, observed, "date ladder violates conservative monotonic price ordering"))
    return anomalies


def _duplicate_price_anomalies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        threshold_value = ""
        direction = ""
        if isinstance(item.get("threshold"), dict):
            threshold_value = str(item["threshold"].get("value"))
            direction = str(item["threshold"].get("direction") or "")
        date_value = str(item.get("date_value") or "")
        if not threshold_value and not date_value:
            continue
        groups[(item["domain"], item["ladder_key"], str(item["row"].get("outcome") or ""), direction, threshold_value + "|" + date_value)].append(item)

    anomalies: list[dict[str, Any]] = []
    for group in groups.values():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: float(item["ask"]))
        low = ordered[0]
        high = ordered[-1]
        if float(high["ask"]) - float(low["ask"]) > _DUPLICATE_PRICE_TOLERANCE:
            anomalies.append(
                _anomaly_row(
                    high,
                    low,
                    "PRICE_LADDER_ANOMALY",
                    "duplicate/same ladder rung should not have materially different asks",
                    f"ask gap {float(high['ask']) - float(low['ask']):.4f} across apparently equivalent ladder rung",
                    "duplicate ladder rung has materially different price; review market wording and token mapping",
                )
            )
    return anomalies


def _anomaly_row(item: dict[str, Any], comparison: dict[str, Any], family: str, expected: str, observed: str, why: str) -> dict[str, Any]:
    row = item["row"]
    comp = comparison["row"]
    threshold = item.get("threshold") if isinstance(item.get("threshold"), dict) else {}
    return {
        "run_id": row.get("run_id"),
        "iteration": row.get("iteration"),
        "timestamp": row.get("timestamp"),
        "alpha_family": family,
        "anomaly_type": family,
        "recommended_action": "REVIEW_MANUALLY",
        "domain": item.get("domain"),
        "ladder_key": item.get("ladder_key"),
        "market_id": row.get("market_id"),
        "token_id": row.get("token_id"),
        "question": row.get("question"),
        "outcome": row.get("outcome"),
        "category": row.get("category"),
        "tags": row.get("tags"),
        "best_bid": row.get("best_bid"),
        "best_ask": row.get("best_ask"),
        "spread": row.get("spread"),
        "depth_top": row.get("depth_top"),
        "volume_24h": row.get("volume_24h"),
        "liquidity": row.get("liquidity"),
        "end_time": row.get("end_time"),
        "hours_to_expiry": row.get("hours_to_expiry"),
        "threshold_value": threshold.get("value"),
        "threshold_direction": threshold.get("direction"),
        "date_value": item.get("date_value"),
        "comparison_market_id": comp.get("market_id"),
        "comparison_token_id": comp.get("token_id"),
        "comparison_question": comp.get("question"),
        "comparison_best_ask": comp.get("best_ask"),
        "expected_relation": expected,
        "observed_relation": observed,
        "why_flagged": why,
    }


def _parse_threshold(question: str) -> dict[str, Any] | None:
    match = _THRESHOLD_RE.search(question)
    if not match:
        return None
    direction_text = match.group("direction").lower()
    direction = "below" if direction_text in {"below", "under", "less than", "at most"} else "above"
    value = float(match.group("number").replace(",", ""))
    suffix = (match.group("suffix") or "").lower().strip()
    if suffix == "k":
        value *= 1_000
    elif suffix == "m":
        value *= 1_000_000
    elif suffix == "b":
        value *= 1_000_000_000
    return {"direction": direction, "value": value, "span": match.span()}


def _parse_date_key(question: str) -> str | None:
    iso = _ISO_DATE_RE.search(question)
    if iso:
        year, month, day = iso.groups()
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    match = _MONTH_RE.search(question)
    if not match:
        return None
    month_text = match.group("month").lower().rstrip(".")
    month = _MONTHS.get(month_text)
    day = int(match.group("day"))
    year = int(match.group("year") or 0)
    if not month:
        return None
    # Unknown year remains sortable within a same-year session but visibly marked.
    prefix = f"{year:04d}" if year else "0000"
    return f"{prefix}-{month:02d}-{day:02d}"


def _normalize_ladder_key(question: str, threshold: dict[str, Any] | None, date_value: str | None) -> str:
    text = question.lower()
    text = _THRESHOLD_RE.sub("<threshold>", text)
    text = _ISO_DATE_RE.sub("<date>", text)
    text = _MONTH_RE.sub("<date>", text)
    text = re.sub(r"\b20\d{2}\b", "<year>", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" ?!.")[:180]


def _num(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except Exception:
        return None
