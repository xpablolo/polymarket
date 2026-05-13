"""Threshold and fee sensitivity diagnostics for metadata-only sports research."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

THRESHOLDS = [0.000, 0.005, 0.010, 0.015, 0.020, 0.030, 0.050]
FEE_RATES = [0.00, 0.01, 0.02, 0.03, 0.04, 0.05]


def threshold_sensitivity(rows: list[dict[str, Any]], thresholds: list[float] | None = None) -> list[dict[str, Any]]:
    thresholds = thresholds or THRESHOLDS
    output: list[dict[str, Any]] = []
    for threshold in thresholds:
        eligible = [row for row in rows if _candidate_at_threshold(row, threshold)]
        nets = [_float(row.get("net_edge_after_fee")) for row in eligible]
        nets = [value for value in nets if value is not None]
        output.append(
            {
                "threshold": threshold,
                "would_open_buy_count_at_threshold": len(eligible),
                "avg_net_edge_at_threshold": (sum(nets) / len(nets)) if nets else None,
                "max_net_edge_at_threshold": max(nets) if nets else None,
                "candidates_by_market_type": dict(Counter(str(row.get("external_market_type") or row.get("market_type") or "UNKNOWN") for row in eligible)),
                "candidates_by_sport_key": dict(Counter(str(row.get("sport_key") or "UNKNOWN") for row in eligible)),
                "candidates_by_bookmaker": dict(Counter(str(row.get("bookmaker") or "UNKNOWN") for row in eligible)),
            }
        )
    return output


def fee_sensitivity(rows: list[dict[str, Any]], fee_rates: list[float] | None = None) -> list[dict[str, Any]]:
    fee_rates = fee_rates or FEE_RATES
    output: list[dict[str, Any]] = []
    for row in rows:
        fair_prob = _float(row.get("fair_prob") or row.get("implied_prob_devigged"))
        price = _float(row.get("preview_book_best_ask") or row.get("best_ask") or row.get("executable_buy_price"))
        gross = _float(row.get("gross_edge"))
        if gross is None and fair_prob is not None and price is not None:
            gross = fair_prob - price
        for fee_rate in fee_rates:
            fee = fee_rate * price * (1.0 - price) if price is not None else None
            net = gross - (fee or 0.0) if gross is not None else None
            item = dict(row)
            item.update(
                {
                    "fee_rate_scenario": fee_rate,
                    "gross_edge_scenario": gross,
                    "fee_per_share_scenario": fee,
                    "net_edge_after_fee_scenario": net,
                    "scenario_positive": bool(net is not None and net > 0),
                    "scenario_above_0_02": bool(net is not None and net >= 0.02),
                }
            )
            output.append(item)
    return output


def fee_sensitivity_summary(rows: list[dict[str, Any]], fee_rates: list[float] | None = None, threshold: float = 0.02) -> dict[str, Any]:
    scenario_rows = fee_sensitivity(rows, fee_rates)
    by_fee: dict[float, list[dict[str, Any]]] = defaultdict(list)
    for row in scenario_rows:
        by_fee[float(row["fee_rate_scenario"])].append(row)
    summary = {}
    for fee, group in sorted(by_fee.items()):
        nets = [_float(row.get("net_edge_after_fee_scenario")) for row in group]
        nets = [value for value in nets if value is not None]
        summary[f"fee_{fee:.2f}"] = {
            "positive_count": sum(1 for value in nets if value > 0),
            "above_threshold_count": sum(1 for value in nets if value >= threshold),
            "avg_net_edge": (sum(nets) / len(nets)) if nets else None,
            "max_net_edge": max(nets) if nets else None,
        }
    gross_values = [_float(row.get("gross_edge")) for row in rows]
    gross_values = [value for value in gross_values if value is not None]
    base_positive = summary.get("fee_0.00", {}).get("positive_count", 0)
    sports_fee_positive = summary.get("fee_0.03", {}).get("positive_count", 0)
    return {
        "by_fee": summary,
        "opportunities_lost_due_to_fee_0_to_0_03": int(base_positive or 0) - int(sports_fee_positive or 0),
        "average_fee_impact_0_03": _average_fee_impact(scenario_rows, 0.00, 0.03),
        "max_gross_edge": max(gross_values) if gross_values else None,
        "max_net_edge_fee_0_03": summary.get("fee_0.03", {}).get("max_net_edge"),
    }


def _candidate_at_threshold(row: dict[str, Any], threshold: float) -> bool:
    if str(row.get("paper_preview_reason") or "") in {"SELL_CANDIDATE_BLOCKED", "BOOK_HEALTH_ONLY", "NO_BID_ASK", "HALFTIME_NOT_SUPPORTED", "UNSUPPORTED_MARKET_SUBTYPE"}:
        return False
    net = _float(row.get("net_edge_after_fee"))
    return bool(net is not None and net >= threshold)


def _average_fee_impact(rows: list[dict[str, Any]], fee_a: float, fee_b: float) -> float | None:
    by_key: dict[tuple[str, str], dict[float, float]] = defaultdict(dict)
    for index, row in enumerate(rows):
        key = (str(row.get("token_id") or index), str(row.get("question") or ""))
        net = _float(row.get("net_edge_after_fee_scenario"))
        if net is not None:
            by_key[key][float(row.get("fee_rate_scenario") or 0.0)] = net
    diffs = [values[fee_a] - values[fee_b] for values in by_key.values() if fee_a in values and fee_b in values]
    return (sum(diffs) / len(diffs)) if diffs else None


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = ["THRESHOLDS", "FEE_RATES", "threshold_sensitivity", "fee_sensitivity", "fee_sensitivity_summary"]
