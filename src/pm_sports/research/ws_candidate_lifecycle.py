"""Candidate lifecycle analytics from read-only WS book states and stored fair value."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.market_universe import profile_reports_dir


READY_LATEST = "football_ready_for_paper_latest.csv"
FAIR_VALUE_LATEST = "processed/external_fair_value/external_fair_value_football_latest.csv"


def build_ws_candidate_lifecycle(
    *,
    states: list[dict[str, Any]],
    events: list[dict[str, Any]],
    config: EffectiveConfig,
    data_dir: str | Path,
    fair_value_csv: str | Path | None = None,
    ready_csv: str | Path | None = None,
    include_research_candidates: bool = False,
    min_edge_net: float | None = None,
    max_spread: float | None = None,
) -> list[dict[str, Any]]:
    candidates = load_lifecycle_candidates(data_dir, fair_value_csv=fair_value_csv, ready_csv=ready_csv, include_research_candidates=include_research_candidates)
    state_by_token = {str(row.get("token_id") or ""): row for row in states}
    events_by_token: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        events_by_token.setdefault(str(event.get("token_id") or ""), []).append(event)
    rows = []
    for candidate in candidates:
        token = str(candidate.get("token_id") or "")
        state = state_by_token.get(token)
        fair_prob = _float_or_none(candidate.get("implied_prob_devigged") or candidate.get("external_fair_prob"))
        if state is None:
            rows.append(_missing_candidate_row(candidate, fair_prob, reason="NOT_IN_TRACKED_TOKENS"))
            continue
        edge_values = edge_series(fair_prob, state, events_by_token.get(token, []), config, min_edge_net=min_edge_net, max_spread=max_spread)
        final_edge = edge_values[-1] if edge_values else None
        reason = lifecycle_reason(state, final_edge, config, min_edge_net=min_edge_net, max_spread=max_spread)
        rows.append(
            {
                "token_id": token,
                "market_id": candidate.get("market_id", state.get("market_id", "")),
                "question": candidate.get("question", state.get("question", "")),
                "outcome": candidate.get("outcome", state.get("outcome", "")),
                "external_fair_prob": fair_prob,
                "current_bid": state.get("best_bid", ""),
                "current_ask": state.get("best_ask", ""),
                "current_mid": state.get("mid", ""),
                "current_spread": state.get("spread", ""),
                "current_depth": state.get("depth_top", ""),
                "current_buy_net_edge": final_edge,
                "is_still_candidate_ws": reason == "STILL_CANDIDATE",
                "reason_if_not_ws": reason,
                "initial_edge": edge_values[0] if edge_values else None,
                "final_edge": final_edge,
                "min_edge": min(edge_values) if edge_values else None,
                "max_edge": max(edge_values) if edge_values else None,
                "edge_change": (final_edge - edge_values[0]) if edge_values and final_edge is not None else None,
                "lifetime_seconds": _lifetime_seconds(state.get("first_seen_at"), state.get("last_updated_at")),
                "first_seen_at": state.get("first_seen_at", ""),
                "last_seen_at": state.get("last_updated_at", ""),
                "lost_count": count_lost(edge_values, config, min_edge_net=min_edge_net),
                "recovered_count": count_recovered(edge_values, config, min_edge_net=min_edge_net),
            }
        )
    return rows


def load_lifecycle_candidates(data_dir: str | Path, *, fair_value_csv: str | Path | None, ready_csv: str | Path | None, include_research_candidates: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if ready_csv:
        rows.extend(load_ready_candidates(resolve_ready_csv(data_dir, ready_csv)))
    elif fair_value_csv:
        rows.extend(load_fair_value_candidates(resolve_fair_value_csv(data_dir, fair_value_csv), include_research_candidates=True))
    elif not include_research_candidates:
        rows.extend(load_ready_candidates(resolve_ready_csv(data_dir, None)))
    if include_research_candidates or not rows:
        rows.extend(load_fair_value_candidates(resolve_fair_value_csv(data_dir, fair_value_csv), include_research_candidates=include_research_candidates))
    return _dedupe_by_token(rows)


def load_ready_candidates(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.exists():
        return []
    rows = _load_csv(path)
    return [row for row in rows if str(row.get("token_id") or "").strip() and ("eligible_for_paper" not in row or _truthy(row.get("eligible_for_paper")))]


def load_fair_value_candidates(path: Path | None, *, include_research_candidates: bool) -> list[dict[str, Any]]:
    if path is None or not path.exists():
        return []
    rows = _load_csv(path)
    output = []
    for row in rows:
        if not str(row.get("token_id") or "").strip():
            continue
        high_confidence = row.get("match_decision") == "MATCH_HIGH_CONFIDENCE" or str(row.get("match_confidence") or "").lower() == "high"
        if _truthy(row.get("eligible_for_paper")) or (include_research_candidates and (_truthy(row.get("candidate_buy")) or _truthy(row.get("candidate")) or high_confidence)):
            output.append(row)
    return output


def lifecycle_reason(state: dict[str, Any], buy_edge: float | None, config: EffectiveConfig, *, min_edge_net: float | None = None, max_spread: float | None = None) -> str:
    if state.get("last_event_type") == "market_resolved" or state.get("status") == "MARKET_RESOLVED":
        return "MARKET_RESOLVED"
    if state.get("best_bid") in (None, "") or state.get("best_ask") in (None, ""):
        return "NO_BID_ASK"
    spread = _float_or_none(state.get("spread"))
    effective_max_spread = config.max_spread if max_spread is None else max_spread
    if effective_max_spread is not None and spread is not None and spread > effective_max_spread:
        return "SPREAD_TOO_WIDE"
    if (_float_or_none(state.get("depth_top")) or 0.0) <= 0:
        return "ZERO_DEPTH"
    if int(_float_or_none(state.get("update_count")) or 0) <= 0:
        return "BOOK_STALE"
    threshold = config.min_edge_net if min_edge_net is None else float(min_edge_net)
    if buy_edge is None or buy_edge < threshold:
        return "EDGE_TOO_SMALL"
    return "STILL_CANDIDATE"


def edge_series(fair_prob: float | None, state: dict[str, Any], events: list[dict[str, Any]], config: EffectiveConfig, *, min_edge_net: float | None, max_spread: float | None) -> list[float]:
    if fair_prob is None:
        return []
    asks = []
    initial_ask = _float_or_none(state.get("initial_rest_best_ask") or state.get("initial_best_ask"))
    if initial_ask is not None:
        asks.append(initial_ask)
    for event in events:
        ask = _float_or_none(event.get("best_ask"))
        if ask is not None:
            asks.append(ask)
    final_ask = _float_or_none(state.get("best_ask"))
    if final_ask is not None:
        asks.append(final_ask)
    fee_slippage = float(config.fee_rate_default or 0.0) + float(config.slippage_buffer or 0.0)
    return [fair_prob - ask - fee_slippage for ask in asks]


def count_lost(edges: list[float], config: EffectiveConfig, *, min_edge_net: float | None) -> int:
    threshold = config.min_edge_net if min_edge_net is None else float(min_edge_net)
    count = 0
    was_ok = bool(edges and edges[0] >= threshold)
    for edge in edges[1:]:
        is_ok = edge >= threshold
        if was_ok and not is_ok:
            count += 1
        was_ok = is_ok
    return count


def count_recovered(edges: list[float], config: EffectiveConfig, *, min_edge_net: float | None) -> int:
    threshold = config.min_edge_net if min_edge_net is None else float(min_edge_net)
    count = 0
    was_ok = bool(edges and edges[0] >= threshold)
    for edge in edges[1:]:
        is_ok = edge >= threshold
        if not was_ok and is_ok:
            count += 1
        was_ok = is_ok
    return count


def resolve_ready_csv(data_dir: str | Path, ready_csv: str | Path | None) -> Path | None:
    if ready_csv:
        source = Path(ready_csv)
        if source.exists():
            return source
        return None
    reports = profile_reports_dir(data_dir, "football_only")
    latest = reports / READY_LATEST
    if latest.exists():
        return latest
    candidates = sorted(item for item in reports.glob("football_ready_for_paper_*.csv") if item.name != READY_LATEST)
    return candidates[-1] if candidates else None


def resolve_fair_value_csv(data_dir: str | Path, fair_value_csv: str | Path | None) -> Path | None:
    if fair_value_csv:
        source = Path(fair_value_csv)
        return source if source.exists() else None
    source = Path(data_dir) / FAIR_VALUE_LATEST
    return source if source.exists() else None


def _missing_candidate_row(candidate: dict[str, Any], fair_prob: float | None, *, reason: str) -> dict[str, Any]:
    return {"token_id": candidate.get("token_id", ""), "market_id": candidate.get("market_id", ""), "question": candidate.get("question", ""), "outcome": candidate.get("outcome", ""), "external_fair_prob": fair_prob, "is_still_candidate_ws": False, "reason_if_not_ws": reason}


def _dedupe_by_token(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = set()
    output = []
    for row in rows:
        token = str(row.get("token_id") or "").strip()
        if token and token not in seen:
            seen.add(token)
            output.append(row)
    return output


def _load_csv(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes", "y"}


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _lifetime_seconds(first: Any, last: Any) -> float | None:
    try:
        if not first or not last:
            return None
        return (datetime.fromisoformat(str(last)) - datetime.fromisoformat(str(first))).total_seconds()
    except ValueError:
        return None


__all__ = ["build_ws_candidate_lifecycle", "lifecycle_reason", "edge_series", "count_lost", "count_recovered"]
