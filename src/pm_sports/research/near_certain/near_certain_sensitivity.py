"""Hypothetical filter sensitivity diagnostics for near-certain sessions.

The official scanner decision is not changed here. This module replays already
observed public rows through alternate filter thresholds and labels every result
as hypothetical diagnostics only.
"""

from __future__ import annotations

import csv
import itertools
import statistics
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from pm_sports.research.near_certain.near_certain_filters import NearCertainConfig, filter_candidate

MIN_PRICE_SCENARIOS = [0.950, 0.960, 0.965, 0.970, 0.975]
MAX_PRICE_SCENARIOS = [0.990, 0.995, 0.997, 0.999]
MIN_NET_RETURN_SCENARIOS = [0.001, 0.003, 0.005, 0.010, 0.020]
MIN_DEPTH_TOP_SCENARIOS = [25, 50, 100, 250, 500]
MAX_DAYS_TO_EXPIRY_SCENARIOS = [3, 7, 14, 30]

FILTER_SENSITIVITY_COLUMNS = [
    "scenario_id",
    "min_price",
    "max_price",
    "min_net_return",
    "min_depth_top",
    "max_days_to_expiry",
    "total_rows_evaluated",
    "official_candidate_count",
    "hypothetical_candidate_count",
    "delta_vs_official_candidates",
    "high_confidence_count",
    "review_manually_count",
    "watch_count",
    "rejected_count",
    "manual_review_family_count",
    "watch_only_family_count",
    "avg_best_ask",
    "avg_net_return_if_correct",
    "median_net_return_if_correct",
    "max_net_return_if_correct",
    "avg_net_return_per_day",
    "avg_confidence_score",
    "top_rejection_reason",
    "top_rejection_count",
    "is_official_config",
    "decision_scope",
]


def build_filter_sensitivity(rows: list[dict[str, Any]], official_cfg: NearCertainConfig) -> list[dict[str, Any]]:
    official_candidate_count = sum(1 for row in rows if filter_candidate(row, official_cfg)[0])
    scenarios: list[dict[str, Any]] = []
    scenario_id = 0
    for min_price, max_price, min_net, min_depth, max_days in itertools.product(
        MIN_PRICE_SCENARIOS,
        MAX_PRICE_SCENARIOS,
        MIN_NET_RETURN_SCENARIOS,
        MIN_DEPTH_TOP_SCENARIOS,
        MAX_DAYS_TO_EXPIRY_SCENARIOS,
    ):
        scenario_id += 1
        cfg = replace(
            official_cfg,
            min_price=float(min_price),
            max_price=float(max_price),
            min_net_return=float(min_net),
            min_depth_top=float(min_depth),
            max_days_to_expiry=float(max_days),
        )
        accepted: list[dict[str, Any]] = []
        rejected = Counter()
        for row in rows:
            ok, reason = filter_candidate(row, cfg)
            if ok:
                accepted.append(row)
            else:
                rejected[reason] += 1
        top_reason, top_count = rejected.most_common(1)[0] if rejected else ("", 0)
        net_values = [_num(row.get("net_return_if_correct")) for row in accepted]
        net_values = [v for v in net_values if v is not None]
        scenario = {
            "scenario_id": scenario_id,
            "min_price": f"{min_price:.3f}",
            "max_price": f"{max_price:.3f}",
            "min_net_return": f"{min_net:.3f}",
            "min_depth_top": int(min_depth),
            "max_days_to_expiry": int(max_days),
            "total_rows_evaluated": len(rows),
            "official_candidate_count": official_candidate_count,
            "hypothetical_candidate_count": len(accepted),
            "delta_vs_official_candidates": len(accepted) - official_candidate_count,
            "high_confidence_count": sum(1 for row in accepted if str(row.get("recommendation") or "") == "HIGH_CONFIDENCE_RESEARCH"),
            "review_manually_count": sum(1 for row in accepted if str(row.get("recommendation") or "") == "REVIEW_MANUALLY"),
            "watch_count": sum(1 for row in accepted if str(row.get("recommendation") or "") == "WATCH"),
            "rejected_count": len(rows) - len(accepted),
            "manual_review_family_count": sum(1 for row in accepted if str(row.get("alpha_family_recommended_action") or "") == "REVIEW_MANUALLY"),
            "watch_only_family_count": sum(1 for row in accepted if str(row.get("alpha_family_recommended_action") or "") == "WATCH_ONLY"),
            "avg_best_ask": _avg(_num(row.get("best_ask")) for row in accepted),
            "avg_net_return_if_correct": _avg(iter(net_values)),
            "median_net_return_if_correct": round(statistics.median(net_values), 6) if net_values else None,
            "max_net_return_if_correct": round(max(net_values), 6) if net_values else None,
            "avg_net_return_per_day": _avg(_num(row.get("net_return_per_day")) for row in accepted),
            "avg_confidence_score": _avg(_num(row.get("confidence_score")) for row in accepted),
            "top_rejection_reason": top_reason,
            "top_rejection_count": top_count,
            "is_official_config": _matches_official(cfg, official_cfg),
            "decision_scope": "HYPOTHETICAL_DIAGNOSTIC_ONLY",
        }
        scenarios.append(scenario)
    return scenarios


def top_sensitivity_scenarios(rows: list[dict[str, Any]], *, limit: int = 8) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: (
            int(row.get("hypothetical_candidate_count") or 0),
            float(row.get("avg_net_return_if_correct") or -999),
            float(row.get("avg_confidence_score") or -999),
        ),
        reverse=True,
    )[:limit]


def write_filter_sensitivity_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FILTER_SENSITIVITY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _matches_official(cfg: NearCertainConfig, official_cfg: NearCertainConfig) -> bool:
    return (
        abs(cfg.min_price - official_cfg.min_price) < 1e-12
        and abs(cfg.max_price - official_cfg.max_price) < 1e-12
        and abs(cfg.min_net_return - official_cfg.min_net_return) < 1e-12
        and abs(cfg.min_depth_top - official_cfg.min_depth_top) < 1e-12
        and abs(cfg.max_days_to_expiry - official_cfg.max_days_to_expiry) < 1e-12
    )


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
