"""External fair value research table for football.

Research-only. No paper trades, no live orders, no authenticated endpoints.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.loaders import write_rows_csv
from pm_sports.data.market_universe import NO_FOOTBALL_MARKETS_MESSAGE, profile_reports_dir
from pm_sports.math.odds_math import normalize_external_market_type
from pm_sports.research.football_matching import (
    load_team_aliases,
    match_polymarket_to_external,
    normalize_team_name,
    normalize_text,
)

REJECTION_REASONS = {
    "NO_MATCH",
    "AMBIGUOUS_MATCH",
    "NO_BID_ASK",
    "SPREAD_TOO_WIDE",
    "ZERO_DEPTH",
    "EDGE_TOO_SMALL",
    "OVERROUND_TOO_HIGH",
    "MARKET_TYPE_NOT_ALLOWED",
    "LOW_MATCH_CONFIDENCE",
}
ALLOWED_FAIR_VALUE_MARKET_TYPES = {"match_winner", "1x2", "two_way", "over_under", "to_advance", "tournament_winner", "next_goal"}
DEFAULT_MAX_REASONABLE_OVERROUND = 0.15


def build_external_fair_value_rows(
    markets: list[dict[str, Any]],
    snapshots: list[dict[str, Any]],
    external_rows: list[dict[str, Any]],
    config: EffectiveConfig,
    *,
    match_result: dict[str, list[dict[str, Any]]] | None = None,
    aliases: dict[str, str] | None = None,
    max_reasonable_overround: float = DEFAULT_MAX_REASONABLE_OVERROUND,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    aliases = aliases or load_team_aliases()
    match_result = match_result or match_polymarket_to_external(markets, external_rows, aliases=aliases)
    football_markets = [market for market in markets if market.get("sport") == "football"]
    snapshots_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for snapshot in snapshots:
        snapshots_by_market[str(snapshot.get("market_id", ""))].append(snapshot)

    matches_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in match_result.get("matched", []):
        matches_by_market[str(item["market"].get("market_id", ""))].append(item)
    ambiguous_market_ids = {str(item["market"].get("market_id", "")) for item in match_result.get("ambiguous_matches", [])}

    rows: list[dict[str, Any]] = []
    for market in football_markets:
        market_id = str(market.get("market_id", ""))
        market_snapshots = snapshots_by_market.get(market_id) or [_empty_snapshot_for_market(market)]
        if market_id in ambiguous_market_ids:
            for snapshot in market_snapshots:
                rows.append(_base_row(market, snapshot, rejection_reason="AMBIGUOUS_MATCH"))
            continue
        market_matches = matches_by_market.get(market_id, [])
        if not market_matches:
            for snapshot in market_snapshots:
                rows.append(_base_row(market, snapshot, rejection_reason="NO_MATCH"))
            continue
        for match in market_matches:
            group = match["external_group"]
            for snapshot in market_snapshots:
                if match.get("decision") != "MATCH_HIGH_CONFIDENCE" or match.get("confidence") != "high":
                    rows.append(_base_row(market, snapshot, match=match, external_group=group, rejection_reason="LOW_MATCH_CONFIDENCE"))
                    continue
                if not group.get("valid_market_group"):
                    rows.append(_base_row(market, snapshot, match=match, external_group=group, rejection_reason="OVERROUND_TOO_HIGH"))
                    continue
                fair = fair_probability_for_snapshot(snapshot, market, group["rows"], aliases=aliases)
                if fair is None:
                    rows.append(_base_row(market, snapshot, match=match, external_group=group, rejection_reason="NO_MATCH"))
                    continue
                row = _row_with_fair_value(market, snapshot, match, group, fair, config, max_reasonable_overround=max_reasonable_overround)
                rows.append(row)
    return rows, match_result


def fair_probability_for_snapshot(snapshot: dict[str, Any], market: dict[str, Any], external_rows: list[dict[str, Any]], *, aliases: dict[str, str] | None = None) -> dict[str, Any] | None:
    aliases = aliases or {}
    if not external_rows:
        return None
    outcome = str(snapshot.get("outcome", ""))
    direct = _find_external_outcome(outcome, external_rows, aliases=aliases)
    if direct is not None:
        return _fair_from_external_row(direct)

    outcome_norm = normalize_team_name(outcome, aliases)
    if outcome_norm in {"yes", "y", "si", "sí"}:
        yes_row = _infer_yes_external_row(market, external_rows, aliases=aliases)
        return _fair_from_external_row(yes_row) if yes_row else None
    if outcome_norm in {"no", "n"}:
        yes_row = _infer_yes_external_row(market, external_rows, aliases=aliases)
        if not yes_row:
            return None
        yes_fair = _fair_from_external_row(yes_row)
        if yes_fair.get("implied_prob_devigged") is None:
            return None
        complemented = dict(yes_fair)
        complemented["outcome"] = f"NOT {yes_fair.get('outcome', '')}".strip()
        complemented["decimal_odds"] = None
        complemented["implied_prob_raw"] = None if yes_fair.get("implied_prob_raw") is None else max(0.0, 1.0 - float(yes_fair["implied_prob_raw"]))
        complemented["implied_prob_devigged"] = max(0.0, 1.0 - float(yes_fair["implied_prob_devigged"]))
        return complemented
    return None


def save_external_fair_value_report(
    rows: list[dict[str, Any]],
    match_result: dict[str, list[dict[str, Any]]],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    universe_profile: str = "football_only",
    command: str = "external-fair-value-report",
    parameters: dict[str, Any] | None = None,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    processed_dir = data_dir / "processed" / "external_fair_value"
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    processed_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    processed_csv = processed_dir / f"external_fair_value_football_{stamp}.csv"
    latest_processed_csv = processed_dir / "external_fair_value_football_latest.csv"
    report_csv = reports_dir / f"external_fair_value_football_{stamp}.csv"
    report_md = reports_dir / f"external_fair_value_football_{stamp}.md"
    write_rows_csv(processed_csv, rows)
    write_rows_csv(latest_processed_csv, rows)
    write_rows_csv(report_csv, rows)
    report_md.write_text(render_external_fair_value_markdown(rows, match_result, config), encoding="utf-8")
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored public CLOB /book snapshots", "stored football market universe", "local external odds CSV"],
        "command": command,
        "parameters": parameters or {},
        "universe_profile": universe_profile,
        "filters_applied": {"football_only": universe_profile == "football_only"},
        "errors": [row for row in rows if row.get("warning")],
    }
    return {
        "processed_csv": processed_csv,
        "latest_processed_csv": latest_processed_csv,
        "report_csv": report_csv,
        "report_markdown": report_md,
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(rows), run_meta=run_meta),
        "latest_processed_csv_meta": write_artifact_metadata(latest_processed_csv, row_count=len(rows), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(rows), run_meta=run_meta),
        "report_markdown_meta": write_artifact_metadata(report_md, row_count=len(rows), run_meta=run_meta),
    }


def render_external_fair_value_markdown(rows: list[dict[str, Any]], match_result: dict[str, list[dict[str, Any]]], config: EffectiveConfig) -> str:
    reason_counts = Counter(str(row.get("rejection_reason") or "CANDIDATE") for row in rows)
    candidate_rows = [row for row in rows if row.get("candidate")]
    confidence_counts = Counter(str(row.get("match_confidence") or "none") for row in rows)
    lines = [
        "# External fair value football report",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "## Summary",
        f"- rows: {len(rows)}",
        f"- matches: {len(match_result.get('matched', []))}",
        f"- high-confidence matches: {sum(1 for item in match_result.get('matched', []) if item.get('decision') == 'MATCH_HIGH_CONFIDENCE')}",
        f"- ambiguous matches: {len(match_result.get('ambiguous_matches', []))}",
        f"- unmatched PM: {len(match_result.get('unmatched_polymarket', []))}",
        f"- unmatched external: {len(match_result.get('unmatched_external', []))}",
        f"- candidates: {len(candidate_rows)}",
        f"- min_edge_net: {config.min_edge_net}",
        f"- max_spread: {config.max_spread}",
        "",
        "## Manual review",
        "- No usar candidates sin revisión manual previa.",
        "- Manual review CSV is generated by football-fair-value and never auto-approves matches.",
        "",
        "## Matching",
        f"- possible matches audited: {len(match_result.get('possible_matches', []))}",
        f"- accepted high-confidence only for fair-value calculations.",
        "",
        "## Fair value",
        "- Fair value is computed only when match decision is MATCH_HIGH_CONFIDENCE, odds group is valid, overround is reasonable, and bid/ask is present.",
        "",
    ]
    if not rows:
        lines.extend(["## Notices", f"- {NO_FOOTBALL_MARKETS_MESSAGE}", ""])
    lines.extend(["## Confidence distribution", *([f"- {key}: {count}" for key, count in confidence_counts.items()] or ["- none"]), ""])
    lines.extend(["## Rejection/candidate distribution", *([f"- {key}: {count}" for key, count in reason_counts.items()] or ["- none"]), ""])
    lines.extend(["## Top candidates", markdown_table(sorted(candidate_rows, key=lambda row: float(row.get("edge_net") or 0.0), reverse=True)[:20]), ""])
    lines.extend(["## Rejected examples", markdown_table([row for row in rows if not row.get("candidate")][:20]), ""])
    lines.extend(["Safety: research table only; no paper trades, no live trades, no orders, no wallet, no keys.", ""])
    return "\n".join(lines)


def _row_with_fair_value(
    market: dict[str, Any],
    snapshot: dict[str, Any],
    match: dict[str, Any],
    group: dict[str, Any],
    fair: dict[str, Any],
    config: EffectiveConfig,
    *,
    max_reasonable_overround: float,
) -> dict[str, Any]:
    row = _base_row(market, snapshot, match=match, external_group=group, fair=fair)
    best_bid = _float_or_none(snapshot.get("best_bid"))
    best_ask = _float_or_none(snapshot.get("best_ask"))
    fair_prob = _float_or_none(fair.get("implied_prob_devigged"))
    fee_slippage = float(config.fee_rate_default or 0.0) + float(config.slippage_buffer or 0.0)
    buy_gross = fair_prob - best_ask if fair_prob is not None and best_ask is not None else None
    sell_gross = best_bid - fair_prob if fair_prob is not None and best_bid is not None else None
    buy_net = buy_gross - fee_slippage if buy_gross is not None else None
    sell_net = sell_gross - fee_slippage if sell_gross is not None else None
    edge_net = max([edge for edge in (buy_net, sell_net) if edge is not None], default=None)
    row.update(
        {
            "executable_buy_price": best_ask,
            "buy_gross_edge": buy_gross,
            "sell_gross_edge": sell_gross,
            "fee_slippage": fee_slippage,
            "buy_net_edge": buy_net,
            "sell_net_edge": sell_net,
            "edge_net": edge_net,
            "candidate_buy": False,
            "candidate_sell": False,
            "candidate": False,
            "rejection_reason": "",
        }
    )
    reason = candidate_rejection_reason(row, config, max_reasonable_overround=max_reasonable_overround)
    if reason:
        row["rejection_reason"] = reason
        return row
    row["candidate_buy"] = bool(buy_net is not None and buy_net >= config.min_edge_net)
    row["candidate_sell"] = bool(sell_net is not None and sell_net >= config.min_edge_net)
    row["candidate"] = bool(row["candidate_buy"] or row["candidate_sell"])
    if not row["candidate"]:
        row["rejection_reason"] = "EDGE_TOO_SMALL"
    return row


def candidate_rejection_reason(row: dict[str, Any], config: EffectiveConfig, *, max_reasonable_overround: float = DEFAULT_MAX_REASONABLE_OVERROUND) -> str:
    if row.get("match_status") == "ambiguous":
        return "AMBIGUOUS_MATCH"
    if row.get("match_status") == "unmatched" or row.get("implied_prob_devigged") in (None, ""):
        return "NO_MATCH"
    pm_type = normalize_external_market_type(str(row.get("market_type", "")))
    ext_type = normalize_external_market_type(str(row.get("external_market_type", "")))
    if pm_type not in ALLOWED_FAIR_VALUE_MARKET_TYPES and ext_type not in ALLOWED_FAIR_VALUE_MARKET_TYPES:
        return "MARKET_TYPE_NOT_ALLOWED"
    if row.get("match_confidence") != "high" or row.get("match_decision") not in (None, "", "MATCH_HIGH_CONFIDENCE"):
        return "LOW_MATCH_CONFIDENCE"
    if row.get("best_bid") in (None, "") or row.get("best_ask") in (None, ""):
        return "NO_BID_ASK"
    spread = _float_or_none(row.get("spread"))
    if config.max_spread is not None and spread is not None and spread > config.max_spread:
        return "SPREAD_TOO_WIDE"
    if _float_or_none(row.get("depth_top")) is None or float(row.get("depth_top") or 0.0) <= 0:
        return "ZERO_DEPTH"
    overround = _float_or_none(row.get("overround"))
    if overround is None or overround > max_reasonable_overround:
        return "OVERROUND_TOO_HIGH"
    edge_net = _float_or_none(row.get("edge_net"))
    if edge_net is None or edge_net < config.min_edge_net:
        return "EDGE_TOO_SMALL"
    return ""


def _base_row(
    market: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    match: dict[str, Any] | None = None,
    external_group: dict[str, Any] | None = None,
    fair: dict[str, Any] | None = None,
    rejection_reason: str = "",
) -> dict[str, Any]:
    match_status = "matched" if match else "unmatched"
    if rejection_reason == "AMBIGUOUS_MATCH":
        match_status = "ambiguous"
    row = {
        "market_id": market.get("market_id", snapshot.get("market_id", "")),
        "token_id": snapshot.get("token_id", ""),
        "question": market.get("question", snapshot.get("question", "")),
        "outcome": snapshot.get("outcome", ""),
        "best_bid": snapshot.get("best_bid"),
        "best_ask": snapshot.get("best_ask"),
        "mid": snapshot.get("mid"),
        "spread": snapshot.get("spread"),
        "depth_top": snapshot.get("depth_top"),
        "liquidity": market.get("liquidity", snapshot.get("liquidity", 0.0)),
        "volume_24h": market.get("volume_24h", snapshot.get("volume_24h", 0.0)),
        "market_type": market.get("market_type", snapshot.get("market_type", "unknown")),
        "match_status": match_status,
        "team_match_score": match.get("team_match_score") if match else None,
        "time_match_score": match.get("time_match_score") if match else None,
        "market_type_match_score": match.get("market_type_match_score") if match else None,
        "outcome_match_score": match.get("outcome_match_score") if match else None,
        "final_match_score": match.get("final_match_score") if match else None,
        "match_confidence": match.get("confidence") if match else None,
        "match_decision": match.get("decision") if match else None,
        "bookmaker": (fair or {}).get("bookmaker") or (external_group or {}).get("bookmaker"),
        "external_event_name": (external_group or {}).get("event_name"),
        "external_market_type": (external_group or {}).get("market_type"),
        "external_outcome": (fair or {}).get("outcome"),
        "decimal_odds": (fair or {}).get("decimal_odds"),
        "implied_prob_raw": (fair or {}).get("implied_prob_raw"),
        "implied_prob_devigged": (fair or {}).get("implied_prob_devigged"),
        "overround": (fair or {}).get("overround"),
        "valid_market_group": (fair or {}).get("valid_market_group"),
        "warning": (fair or {}).get("warning", ""),
        "executable_buy_price": snapshot.get("best_ask"),
        "buy_gross_edge": None,
        "sell_gross_edge": None,
        "fee_slippage": None,
        "buy_net_edge": None,
        "sell_net_edge": None,
        "edge_net": None,
        "candidate_buy": False,
        "candidate_sell": False,
        "candidate": False,
        "rejection_reason": rejection_reason,
    }
    return row


def _fair_from_external_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "bookmaker": row.get("bookmaker"),
        "outcome": row.get("outcome"),
        "decimal_odds": row.get("decimal_odds"),
        "implied_prob_raw": row.get("implied_prob_raw"),
        "implied_prob_devigged": row.get("implied_prob_devigged"),
        "overround": row.get("overround"),
        "valid_market_group": row.get("valid_market_group"),
        "warning": row.get("warning", ""),
    }


def _find_external_outcome(outcome: str, external_rows: list[dict[str, Any]], *, aliases: dict[str, str]) -> dict[str, Any] | None:
    target = normalize_team_name(outcome, aliases)
    for row in external_rows:
        if normalize_team_name(str(row.get("outcome", "")), aliases) == target:
            return row
    if target in {"over", "under", "draw"}:
        for row in external_rows:
            if normalize_text(str(row.get("outcome", "")), aliases) == target:
                return row
    return None


def _infer_yes_external_row(market: dict[str, Any], external_rows: list[dict[str, Any]], *, aliases: dict[str, str]) -> dict[str, Any] | None:
    question = normalize_text(str(market.get("question", "")), aliases)
    if "draw" in question:
        return _find_external_outcome("draw", external_rows, aliases=aliases)
    if re.search(r"(?<![a-z0-9])over(?![a-z0-9])", question):
        return _find_external_outcome("over", external_rows, aliases=aliases)
    if re.search(r"(?<![a-z0-9])under(?![a-z0-9])", question):
        return _find_external_outcome("under", external_rows, aliases=aliases)
    candidates = []
    for row in external_rows:
        outcome_norm = normalize_team_name(str(row.get("outcome", "")), aliases)
        if outcome_norm and re.search(rf"(?<![a-z0-9]){re.escape(outcome_norm)}(?![a-z0-9])", question):
            candidates.append(row)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        # For "Will Home beat Away" choose the team immediately after Will when present.
        for row in candidates:
            outcome_norm = normalize_team_name(str(row.get("outcome", "")), aliases)
            if question.startswith(f"will {outcome_norm} ") or f"will {outcome_norm} beat" in question or f"{outcome_norm} to beat" in question:
                return row
    return None


def _empty_snapshot_for_market(market: dict[str, Any]) -> dict[str, Any]:
    return {
        "market_id": market.get("market_id", ""),
        "token_id": "",
        "outcome": "",
        "question": market.get("question", ""),
        "sport": market.get("sport", "unknown"),
        "market_type": market.get("market_type", "unknown"),
        "liquidity": market.get("liquidity", 0.0),
        "volume_24h": market.get("volume_24h", 0.0),
        "best_bid": None,
        "best_ask": None,
        "mid": None,
        "spread": None,
        "depth_top": 0.0,
    }


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No rows._"
    columns = [
        "candidate",
        "rejection_reason",
        "market_id",
        "token_id",
        "outcome",
        "bookmaker",
        "external_outcome",
        "best_bid",
        "best_ask",
        "implied_prob_devigged",
        "edge_net",
        "spread",
        "depth_top",
        "match_confidence",
        "question",
    ]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


__all__ = [
    "ALLOWED_FAIR_VALUE_MARKET_TYPES",
    "DEFAULT_MAX_REASONABLE_OVERROUND",
    "REJECTION_REASONS",
    "build_external_fair_value_rows",
    "candidate_rejection_reason",
    "fair_probability_for_snapshot",
    "render_external_fair_value_markdown",
    "save_external_fair_value_report",
]
