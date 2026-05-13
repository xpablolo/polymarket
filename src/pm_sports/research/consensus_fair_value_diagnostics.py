"""Consensus fair-value diagnostics across bookmakers.

Diagnostics only: this module does not replace official fair value and never
calls trading/execution code.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import mean, median
from typing import Any


def consensus_diagnostics(rows: list[dict[str, Any]], *, selected_bookmaker: str | None = None) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = (
            _norm(row.get("external_group_id") or row.get("event_name") or row.get("external_event_name")),
            _norm(row.get("market_type") or row.get("external_market_type")),
            _norm(row.get("line") or row.get("external_line")),
            _norm(row.get("outcome") or row.get("external_outcome")),
            _norm(row.get("sport_key")),
        )
        groups[key].append(row)
    output: list[dict[str, Any]] = []
    for key, group_rows in groups.items():
        bookmaker_rows = [row for row in group_rows if _float(row.get("implied_prob_devigged") or row.get("fair_prob")) is not None]
        if len({str(row.get("bookmaker_key") or row.get("bookmaker") or "") for row in bookmaker_rows}) < 2:
            continue
        fairs = [_float(row.get("implied_prob_devigged") or row.get("fair_prob")) for row in bookmaker_rows]
        fairs = [value for value in fairs if value is not None]
        if not fairs:
            continue
        selected = _selected_row(bookmaker_rows, selected_bookmaker)
        pinnacle = _first_bookmaker(bookmaker_rows, "pinnacle")
        lowest = min(bookmaker_rows, key=lambda row: _float(row.get("bookmaker_overround") or row.get("overround")) if _float(row.get("bookmaker_overround") or row.get("overround")) is not None else 999.0)
        selected_fair = _float((selected or {}).get("implied_prob_devigged") or (selected or {}).get("fair_prob"))
        pinnacle_fair = _float((pinnacle or {}).get("implied_prob_devigged") or (pinnacle or {}).get("fair_prob"))
        lowest_fair = _float(lowest.get("implied_prob_devigged") or lowest.get("fair_prob"))
        med = median(fairs)
        avg = mean(fairs)
        output.append(
            {
                "consensus_key": "|".join(key),
                "event_name": group_rows[0].get("event_name") or group_rows[0].get("external_event_name", ""),
                "market_type": group_rows[0].get("market_type") or group_rows[0].get("external_market_type", ""),
                "market_subtype": group_rows[0].get("external_market_subtype") or group_rows[0].get("pm_market_subtype", ""),
                "outcome": group_rows[0].get("outcome") or group_rows[0].get("external_outcome", ""),
                "line": group_rows[0].get("line") or group_rows[0].get("external_line", ""),
                "sport_key": group_rows[0].get("sport_key", ""),
                "bookmakers_count": len({str(row.get("bookmaker_key") or row.get("bookmaker") or "") for row in bookmaker_rows}),
                "fair_prob_by_bookmaker": {str(row.get("bookmaker_key") or row.get("bookmaker") or ""): _float(row.get("implied_prob_devigged") or row.get("fair_prob")) for row in bookmaker_rows},
                "overround_by_bookmaker": {str(row.get("bookmaker_key") or row.get("bookmaker") or ""): _float(row.get("bookmaker_overround") or row.get("overround")) for row in bookmaker_rows},
                "selected_bookmaker_fair": selected_fair,
                "pinnacle_fair": pinnacle_fair,
                "lowest_overround_fair": lowest_fair,
                "median_fair": med,
                "mean_fair": avg,
                "consensus_fair_simple": med,
                "fair_dispersion": max(fairs) - min(fairs),
                "selected_vs_consensus_diff": (selected_fair - med) if selected_fair is not None else None,
                "selected_vs_pinnacle_diff": (selected_fair - pinnacle_fair) if selected_fair is not None and pinnacle_fair is not None else None,
                "selected_creates_edge_consensus_not": False,
                "consensus_confirms_edge": False,
                "high_dispersion": (max(fairs) - min(fairs)) >= 0.03,
                "bookmaker_dependency_score": abs((selected_fair - med) if selected_fair is not None else 0.0),
            }
        )
    return sorted(output, key=lambda row: float(row.get("fair_dispersion") or 0.0), reverse=True)


def _selected_row(rows: list[dict[str, Any]], selected_bookmaker: str | None) -> dict[str, Any] | None:
    if selected_bookmaker:
        found = _first_bookmaker(rows, selected_bookmaker)
        if found:
            return found
    for row in rows:
        if str(row.get("bookmaker_selected") or "").lower() in {"true", "1", "yes"}:
            return row
    return rows[0] if rows else None


def _first_bookmaker(rows: list[dict[str, Any]], bookmaker: str) -> dict[str, Any] | None:
    target = bookmaker.lower()
    for row in rows:
        identity = str(row.get("bookmaker_key") or row.get("bookmaker") or "").lower()
        if target in identity:
            return row
    return None


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


__all__ = ["consensus_diagnostics"]
