"""External fair value research table for football.

Research-only. No paper trades, no live orders, no authenticated endpoints.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.football_market_parsing import infer_market_subtype, parse_football_market_terms
from pm_sports.data.market_universe import NO_FOOTBALL_MARKETS_MESSAGE, profile_reports_dir
from pm_sports.math.odds_math import normalize_external_market_type
from pm_sports.research.fair_probability import resolve_fair_probability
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
    "SPREAD_NOT_SUPPORTED_YET",
    "CORRECT_SCORE_NOT_SUPPORTED_YET",
    "REJECT_OVER_UNDER_LINE_MISMATCH",
    "LOW_MATCH_CONFIDENCE",
    "MANUAL_REVIEW_REQUIRED",
    "MANUAL_REVIEW_REJECTED",
    "MISSING_FAIR_PROB",
    "UNSUPPORTED_FAIR_PROB",
    "UNSUPPORTED_MARKET_SUBTYPE",
    "MARKET_SUBTYPE_MISMATCH",
    "HALFTIME_NOT_SUPPORTED",
    "FIRST_HALF_NOT_SUPPORTED",
    "CORRECT_SCORE_NOT_SUPPORTED",
    "SPREAD_NOT_SUPPORTED",
    "PLAYER_MARKET_NOT_SUPPORTED",
}
ALLOWED_FAIR_VALUE_MARKET_TYPES = {"match_winner", "1x2", "two_way", "over_under", "draw"}
DEFAULT_MAX_REASONABLE_OVERROUND = 0.15
FAIR_PROB_SOURCE_DIRECT = "DIRECT_EXTERNAL_OUTCOME"
FAIR_PROB_SOURCE_COMPLEMENT = "COMPLEMENT_OF_EXTERNAL_OUTCOME"
FAIR_PROB_SOURCE_DERIVED_1X2 = "DERIVED_FROM_1X2_GROUP"
FAIR_PROB_SOURCE_UNSUPPORTED = "UNSUPPORTED"
EXTERNAL_FAIR_VALUE_REQUIRED_COLUMNS = [
    "question",
    "outcome",
    "market_id",
    "token_id",
    "market_type",
    "pm_market_type",
    "pm_market_subtype",
    "external_market_subtype",
    "subtype_match",
    "subtype_match_score",
    "subtype_rejection_reason",
    "pm_subtype_supported",
    "external_subtype_supported",
    "pm_line",
    "pm_handicap",
    "pm_side",
    "best_bid",
    "best_ask",
    "mid",
    "spread",
    "depth_top",
    "liquidity",
    "volume_24h",
    "external_event_name",
    "external_market_type",
    "external_outcome",
    "external_line",
    "external_handicap",
    "bookmaker",
    "decimal_odds",
    "implied_prob_raw",
    "implied_prob_devigged",
    "overround",
    "match_decision",
    "match_confidence",
    "final_match_score",
    "team_match_score",
    "time_match_score",
    "market_type_match_score",
    "outcome_match_score",
    "line_match_score",
    "match_debug_reason",
    "buy_gross_edge",
    "buy_net_edge",
    "sell_gross_edge",
    "sell_net_edge",
    "candidate_buy",
    "candidate_sell",
    "candidate",
    "rejection_reason",
    "review_status",
    "review_notes",
    "paper_action_approval",
        "paper_action_notes",
        "eligible_for_paper",
]
CANDIDATE_REVIEW_COLUMNS = [
    "review_status",
    "review_notes",
    "paper_action_approval",
    "paper_action_notes",
    "question",
    "outcome",
    "market_id",
    "token_id",
    "external_event_name",
    "external_market_type",
    "external_outcome",
    "pm_line",
    "external_line",
    "best_bid",
    "best_ask",
    "implied_prob_devigged",
    "buy_net_edge",
    "sell_net_edge",
    "candidate_buy",
    "candidate_sell",
    "eligible_open_buy",
    "eligible_close_sell",
    "candidate_warning",
    "fair_prob_source",
    "match_decision",
    "match_confidence",
]
READY_FOR_PAPER_COLUMNS = [
    "question",
    "outcome",
    "market_id",
    "token_id",
    "best_ask",
    "implied_prob_devigged",
    "buy_net_edge",
    "depth_top",
    "paper_action_approval",
    "review_status",
    "review_notes",
]
APPROVED_OPEN_BUY = "APPROVED_OPEN_BUY"
BLOCKED_SELL_NO_POSITION = "BLOCKED_SELL_NO_POSITION"
SELL_BLOCKED_NO_POSITION_NOTE = "Semantically valid research candidate, but cannot open paper trade because allow_shorting=false and no existing position."

EXPLICIT_OPEN_BUY_REVIEW_NOTES = {
    (
        "2011794",
        "112483683434484836678748482832719807465289541587350594653864185988895941419634",
    ): "Leeds O/U Over 2.5, market_id 2011794, token_id 112483683434484836678748482832719807465289541587350594653864185988895941419634, external Leeds vs Burnley over_under Over line 2.5.",
    (
        "2019027",
        "9051958124370658812563778849107436647274967727656769497064627894622339079817",
    ): "Arsenal NO, market_id 2019027, token_id 9051958124370658812563778849107436647274967727656769497064627894622339079817, external Arsenal vs Fulham match_winner NOT Arsenal, complement.",
    (
        "2019031",
        "18546105335652622381489300343302021037806614584275784428340145571204074449314",
    ): "Fulham YES, market_id 2019031, token_id 18546105335652622381489300343302021037806614584275784428340145571204074449314, external Arsenal vs Fulham match_winner Fulham, direct.",
}


def build_external_fair_value_rows(
    markets: list[dict[str, Any]],
    snapshots: list[dict[str, Any]],
    external_rows: list[dict[str, Any]],
    config: EffectiveConfig,
    *,
    match_result: dict[str, list[dict[str, Any]]] | None = None,
    aliases: dict[str, str] | None = None,
    review_rows: list[dict[str, Any]] | None = None,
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
    review_lookup = build_review_lookup(review_rows or [])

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
                rows.append(_base_row(market, snapshot, rejection_reason=_unsupported_market_rejection(market) or "NO_MATCH"))
            continue
        for match in market_matches:
            group = match["external_group"]
            for snapshot in market_snapshots:
                if match.get("decision") != "MATCH_HIGH_CONFIDENCE" or match.get("confidence") != "high":
                    rows.append(_base_row(market, snapshot, match=match, external_group=group, rejection_reason=_unsupported_market_rejection(market, group) or "LOW_MATCH_CONFIDENCE"))
                    continue
                fair = fair_probability_for_snapshot(snapshot, market, group["rows"], external_group=group, aliases=aliases)
                if fair is None or fair.get("fair_prob") in (None, ""):
                    reason = _unsupported_market_rejection(market, group) or ("UNSUPPORTED_FAIR_PROB" if fair and fair.get("fair_prob_missing_reason") == "UNSUPPORTED_MARKET_TYPE" else "MISSING_FAIR_PROB")
                    rows.append(_base_row(market, snapshot, match=match, external_group=group, fair=fair, rejection_reason=reason))
                    continue
                row = _row_with_fair_value(market, snapshot, match, group, fair, config, review_lookup=review_lookup, max_reasonable_overround=max_reasonable_overround)
                rows.append(row)
    for row in rows:
        _apply_review_to_row(row, review_lookup, config)
    return rows, match_result


def fair_probability_for_snapshot(snapshot: dict[str, Any], market: dict[str, Any], external_rows: list[dict[str, Any]], *, external_group: dict[str, Any] | None = None, aliases: dict[str, str] | None = None) -> dict[str, Any] | None:
    """Resolve fair probability for a PM token/outcome from a matched provider group."""
    result = resolve_fair_probability(market=market, snapshot=snapshot, external_group=external_group, external_rows=external_rows, aliases=aliases or {})
    row = result.to_row()
    row["outcome"] = row.get("external_outcome", "")
    row["overround"] = row.get("bookmaker_overround")
    row["valid_market_group"] = row.get("group_valid")
    row["implied_prob_devigged"] = row.get("fair_prob")
    return row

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
    _write_fair_value_csv(processed_csv, rows)
    _write_fair_value_csv(latest_processed_csv, rows)
    _write_fair_value_csv(report_csv, rows)
    ready_paths = save_ready_for_paper_report(
        rows,
        config,
        data_dir,
        stamp=stamp,
        universe_profile=universe_profile,
        command=command,
        parameters=parameters,
    )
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
    paths = {
        "processed_csv": processed_csv,
        "latest_processed_csv": latest_processed_csv,
        "report_csv": report_csv,
        "report_markdown": report_md,
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(rows), run_meta=run_meta),
        "latest_processed_csv_meta": write_artifact_metadata(latest_processed_csv, row_count=len(rows), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(rows), run_meta=run_meta),
        "report_markdown_meta": write_artifact_metadata(report_md, row_count=len(rows), run_meta=run_meta),
    }
    paths.update({f"ready_for_paper_{key}": value for key, value in ready_paths.items()})
    return paths


def save_ready_for_paper_report(
    rows: list[dict[str, Any]],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    stamp: str | None = None,
    universe_profile: str = "football_only",
    command: str = "football-fair-value",
    parameters: dict[str, Any] | None = None,
) -> dict[str, Path]:
    """Write metadata-only ready-for-paper report. No broker/paper execution."""
    data_dir = Path(data_dir)
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = stamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ready_rows = eligible_for_paper_rows(rows)
    csv_path = reports_dir / f"football_ready_for_paper_{stamp}.csv"
    md_path = reports_dir / f"football_ready_for_paper_{stamp}.md"
    meta_path = reports_dir / f"football_ready_for_paper_{stamp}.meta.json"
    _write_ordered_csv(csv_path, ready_rows, READY_FOR_PAPER_COLUMNS)
    md_path.write_text(render_ready_for_paper_markdown(ready_rows, config), encoding="utf-8")
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored external fair value rows"],
        "command": command,
        "parameters": parameters or {},
        "universe_profile": universe_profile,
        "filters_applied": {"football_only": universe_profile == "football_only"},
        "errors": [],
    }
    csv_sidecar = write_artifact_metadata(csv_path, row_count=len(ready_rows), run_meta=run_meta)
    md_sidecar = write_artifact_metadata(md_path, row_count=len(ready_rows), run_meta=run_meta)
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "row_count": len(ready_rows),
        "csv": str(csv_path),
        "markdown": str(md_path),
        "csv_meta": str(csv_sidecar),
        "markdown_meta": str(md_sidecar),
        "safety": "metadata only; no trades, no orders, no wallet, no keys, no broker",
    }
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    return {"csv": csv_path, "markdown": md_path, "meta_json": meta_path, "csv_meta": csv_sidecar, "markdown_meta": md_sidecar}


def render_ready_for_paper_markdown(rows: list[dict[str, Any]], config: EffectiveConfig) -> str:
    lines = [
        "# Football ready for paper candidates",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "Ready-for-paper is metadata only: no paper trades, no orders, no broker, no wallet, no keys.",
        "",
        f"- ready_rows: {len(rows)}",
        "",
        "## Candidates",
        _markdown_table_with_columns(rows, READY_FOR_PAPER_COLUMNS),
        "",
    ]
    return "\n".join(lines)


def eligible_for_paper_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if _truthy(row.get("eligible_for_paper"))]


def prepare_candidate_review_csv(
    fair_value_csv: str | Path,
    output: str | Path,
    config: EffectiveConfig,
    *,
    command: str = "prepare-football-paper-review",
) -> dict[str, Any]:
    """Create candidate-level manual review CSV for current research candidates."""
    source = Path(fair_value_csv)
    if not source.exists():
        raise FileNotFoundError(f"fair value CSV not found: {source}")
    with source.open("r", encoding="utf-8", newline="") as handle:
        fair_rows = [dict(row) for row in csv.DictReader(handle)]
    candidate_rows = [row for row in fair_rows if _is_research_candidate(row)]
    review_rows = [_candidate_review_row(row) for row in candidate_rows]
    output_path = Path(output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    _write_ordered_csv(output_path, review_rows, CANDIDATE_REVIEW_COLUMNS)
    matched_explicit = {
        (str(row.get("market_id") or "").strip(), str(row.get("token_id") or "").strip())
        for row in review_rows
        if row.get("paper_action_approval") == APPROVED_OPEN_BUY
    }
    missing_explicit_open_buys = [
        {"market_id": market_id, "token_id": token_id}
        for market_id, token_id in EXPLICIT_OPEN_BUY_REVIEW_NOTES
        if (market_id, token_id) not in matched_explicit
    ]
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": [f"local fair-value CSV: {source}"],
        "command": command,
        "parameters": {"fair_value_csv": str(source), "output": str(output_path)},
        "universe_profile": "football_only",
        "filters_applied": {"research_candidates_only": True},
        "errors": missing_explicit_open_buys,
    }
    meta_path = write_artifact_metadata(output_path, row_count=len(review_rows), run_meta=run_meta)
    metrics = {
        "research_candidates": len(review_rows),
        "approved_candidates": sum(1 for row in review_rows if str(row.get("review_status", "")).upper() == "APPROVED"),
        "approved_open_buy_candidates": sum(1 for row in review_rows if row.get("paper_action_approval") == APPROVED_OPEN_BUY),
        "sell_candidates_blocked_no_position": sum(1 for row in review_rows if row.get("paper_action_approval") == BLOCKED_SELL_NO_POSITION),
        "missing_explicit_open_buys": len(missing_explicit_open_buys),
    }
    return {"csv": output_path, "meta": meta_path, "rows": review_rows, "metrics": metrics, "missing_explicit_open_buys": missing_explicit_open_buys}


def render_external_fair_value_markdown(rows: list[dict[str, Any]], match_result: dict[str, list[dict[str, Any]]], config: EffectiveConfig) -> str:
    reason_counts = Counter(str(row.get("rejection_reason") or "CANDIDATE") for row in rows)
    candidate_rows = [row for row in rows if row.get("candidate")]
    confidence_counts = Counter(str(row.get("match_confidence") or "none") for row in rows)
    metrics = fair_value_metrics(rows, match_result)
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
        f"- research_candidates: {metrics['research_candidates']}",
        f"- approved_candidates: {metrics['approved_candidates']}",
        f"- approved_matches: {metrics['approved_matches']}",
        f"- approved_open_buy_candidates: {metrics['approved_open_buy_candidates']}",
        f"- eligible_for_paper: {metrics['eligible_for_paper']}",
        f"- eligible_for_paper_rows: {metrics['eligible_for_paper_rows']}",
        f"- missing_manual_review: {metrics['missing_manual_review']}",
        f"- rejected_by_manual_review: {metrics['rejected_by_manual_review']}",
        f"- sell_candidates_blocked_no_position: {metrics['sell_candidates_blocked_no_position']}",
        f"- line_mismatch_rejections: {metrics['line_mismatch_rejections']}",
        f"- unsupported_market_type_rejections: {metrics['unsupported_market_type_rejections']}",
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
    lines.extend(["## Ready for paper candidates", _markdown_table_with_columns(eligible_for_paper_rows(rows), READY_FOR_PAPER_COLUMNS), ""])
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
    review_lookup: dict[tuple[str, ...], dict[str, Any]] | None,
    max_reasonable_overround: float,
) -> dict[str, Any]:
    row = _base_row(market, snapshot, match=match, external_group=group, fair=fair)
    best_bid = _float_or_none(snapshot.get("best_bid"))
    best_ask = _float_or_none(snapshot.get("best_ask"))
    fair_prob = _float_or_none(fair.get("fair_prob") if fair.get("fair_prob") not in (None, "") else fair.get("implied_prob_devigged"))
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
            "research_candidate_buy": False,
            "research_candidate_sell": False,
            "eligible_open_buy": False,
            "eligible_close_sell": False,
            "eligible_for_paper": False,
            "review_status": "PENDING",
            "review_notes": "",
            "candidate_warning": "",
            "candidate": False,
            "rejection_reason": "",
        }
    )
    reason = candidate_rejection_reason(row, config, max_reasonable_overround=max_reasonable_overround)
    if reason:
        row["rejection_reason"] = reason
        return row
    row["research_candidate_buy"] = bool(buy_net is not None and buy_net >= config.min_edge_net)
    row["research_candidate_sell"] = bool(sell_net is not None and sell_net >= config.min_edge_net)
    row["candidate_buy"] = row["research_candidate_buy"]
    row["candidate_sell"] = row["research_candidate_sell"]
    row["candidate"] = bool(row["research_candidate_buy"] or row["research_candidate_sell"])
    row["eligible_open_buy"] = bool(row["research_candidate_buy"] and best_ask is not None)
    row["eligible_close_sell"] = False
    _apply_candidate_warnings(row)
    _apply_review_to_row(row, review_lookup or {}, config)
    if not row["candidate"]:
        row["rejection_reason"] = "EDGE_TOO_SMALL"
    return row


def candidate_rejection_reason(row: dict[str, Any], config: EffectiveConfig, *, max_reasonable_overround: float = DEFAULT_MAX_REASONABLE_OVERROUND) -> str:
    if row.get("match_status") == "ambiguous":
        return "AMBIGUOUS_MATCH"
    if row.get("match_status") == "unmatched":
        return "NO_MATCH"
    pm_type = normalize_external_market_type(str(row.get("market_type", "")))
    ext_type = normalize_external_market_type(str(row.get("external_market_type", "")))
    if pm_type in {"spread", "handicap"} or ext_type in {"spread", "handicap"}:
        return "SPREAD_NOT_SUPPORTED"
    if pm_type == "correct_score" or ext_type == "correct_score":
        return "CORRECT_SCORE_NOT_SUPPORTED_YET"
    subtype_reason = str(row.get("subtype_rejection_reason") or "")
    if subtype_reason:
        return subtype_reason
    if row.get("pm_subtype_supported") is False or str(row.get("pm_subtype_supported")).lower() == "false":
        return "UNSUPPORTED_PM_MARKET_SUBTYPE"
    if row.get("subtype_match") is False or str(row.get("subtype_match")).lower() == "false":
        return "MARKET_SUBTYPE_MISMATCH"
    if pm_type not in ALLOWED_FAIR_VALUE_MARKET_TYPES or ext_type not in ALLOWED_FAIR_VALUE_MARKET_TYPES:
        return "MARKET_TYPE_NOT_ALLOWED"
    if row.get("implied_prob_devigged") in (None, "") or row.get("fair_prob") in (None, ""):
        return "UNSUPPORTED_FAIR_PROB" if row.get("fair_prob_missing_reason") == "UNSUPPORTED_MARKET_TYPE" else "MISSING_FAIR_PROB"
    if pm_type == "over_under":
        pm_line = _float_or_none(row.get("pm_line"))
        ext_line = _float_or_none(row.get("external_line"))
        if pm_line is None or ext_line is None or abs(pm_line - ext_line) > 0.01:
            return "REJECT_OVER_UNDER_LINE_MISMATCH"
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


def _unsupported_market_rejection(market: dict[str, Any], external_group: dict[str, Any] | None = None) -> str:
    pm_type = normalize_external_market_type(str(market.get("market_type", "")))
    ext_type = normalize_external_market_type(str((external_group or {}).get("market_type", "")))
    pm_subtype = infer_market_subtype(str(market.get("question") or ""), pm_type, market)
    if not pm_subtype.is_supported_for_external_fair_value:
        return pm_subtype.unsupported_reason or "UNSUPPORTED_PM_MARKET_SUBTYPE"
    if pm_type in {"spread", "handicap"} or ext_type in {"spread", "handicap"}:
        return "SPREAD_NOT_SUPPORTED"
    if pm_type == "correct_score" or ext_type == "correct_score":
        return "CORRECT_SCORE_NOT_SUPPORTED"
    if pm_type and pm_type != "unknown" and pm_type not in ALLOWED_FAIR_VALUE_MARKET_TYPES:
        return "MARKET_TYPE_NOT_ALLOWED"
    if ext_type and ext_type not in ALLOWED_FAIR_VALUE_MARKET_TYPES:
        return "MARKET_TYPE_NOT_ALLOWED"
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
    parsed_pm = parse_football_market_terms(market)
    pm_subtype = infer_market_subtype(str(market.get("question") or snapshot.get("question") or ""), str(market.get("market_type") or snapshot.get("market_type") or ""), market)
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
        "pm_market_type": parsed_pm["pm_market_type"] or market.get("market_type", snapshot.get("market_type", "unknown")),
        "pm_market_subtype": match.get("pm_market_subtype") if match else market.get("pm_market_subtype", pm_subtype.market_subtype),
        "pm_subtype_supported": match.get("pm_subtype_supported") if match else pm_subtype.is_supported_for_external_fair_value,
        "pm_unsupported_reason": market.get("pm_unsupported_reason", pm_subtype.unsupported_reason),
        "external_market_subtype": match.get("external_market_subtype") if match else (external_group or {}).get("external_market_subtype", ""),
        "external_subtype_supported": match.get("external_subtype_supported") if match else (external_group or {}).get("external_supported_for_pm_matching", ""),
        "subtype_match": match.get("subtype_match") if match else "",
        "subtype_match_score": match.get("subtype_match_score") if match else None,
        "subtype_rejection_reason": match.get("subtype_rejection_reason") if match else "",
        "pm_line": parsed_pm["pm_line"],
        "pm_handicap": parsed_pm["pm_handicap"],
        "pm_score_home": parsed_pm["pm_score_home"],
        "pm_score_away": parsed_pm["pm_score_away"],
        "pm_side": parsed_pm["pm_side"],
        "match_status": match_status,
        "team_match_score": match.get("team_match_score") if match else None,
        "time_match_score": match.get("time_match_score") if match else None,
        "market_type_match_score": match.get("market_type_match_score") if match else None,
        "outcome_match_score": match.get("outcome_match_score") if match else None,
        "final_match_score": match.get("final_match_score") if match else None,
        "match_confidence": match.get("confidence") if match else None,
        "match_decision": match.get("decision") if match else None,
        "line_match_score": match.get("line_match_score") if match else None,
        "match_debug_reason": rejection_reason or (match.get("decision") if match else ""),
        "bookmaker": (fair or {}).get("bookmaker") or (external_group or {}).get("bookmaker"),
        "external_event_name": (external_group or {}).get("event_name"),
        "external_market_type": (external_group or {}).get("market_type"),
        "external_outcome": (fair or {}).get("outcome"),
        "external_line": (external_group or {}).get("line"),
        "external_handicap": (external_group or {}).get("handicap"),
        "decimal_odds": (fair or {}).get("decimal_odds"),
        "implied_prob_raw": (fair or {}).get("implied_prob_raw"),
        "implied_prob_devigged": (fair or {}).get("implied_prob_devigged") or (fair or {}).get("fair_prob"),
        "fair_prob": (fair or {}).get("fair_prob") or (fair or {}).get("implied_prob_devigged"),
        "fair_prob_source": (fair or {}).get("fair_prob_source") or FAIR_PROB_SOURCE_UNSUPPORTED,
        "fair_prob_derivation_status": (fair or {}).get("fair_prob_derivation_status", ""),
        "fair_prob_missing_reason": (fair or {}).get("fair_prob_missing_reason", ""),
        "direct_external_outcome": (fair or {}).get("direct_external_outcome", ""),
        "complement_base_outcome": (fair or {}).get("complement_base_outcome", ""),
        "group_outcomes_available": (fair or {}).get("group_outcomes_available", ""),
        "external_group_id": (fair or {}).get("external_group_id") or (external_group or {}).get("group_id", ""),
        "group_valid": (fair or {}).get("group_valid", ""),
        "overround": (fair or {}).get("overround") or (fair or {}).get("bookmaker_overround"),
        "bookmaker_overround": (fair or {}).get("bookmaker_overround") or (fair or {}).get("overround"),
        "valid_market_group": (fair or {}).get("valid_market_group") if (fair or {}).get("valid_market_group") not in (None, "") else (fair or {}).get("group_valid"),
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
        "research_candidate_buy": False,
        "research_candidate_sell": False,
        "eligible_open_buy": False,
        "eligible_close_sell": False,
        "eligible_for_paper": False,
        "review_status": "PENDING",
        "review_notes": "",
        "paper_action_approval": "",
        "paper_action_notes": "",
        "candidate_warning": "",
        "candidate": False,
        "rejection_reason": rejection_reason,
    }
    return row


def _is_research_candidate(row: dict[str, Any]) -> bool:
    return _truthy(row.get("candidate")) or _truthy(row.get("candidate_buy")) or _truthy(row.get("candidate_sell"))


def _candidate_review_row(row: dict[str, Any]) -> dict[str, Any]:
    market_id = str(row.get("market_id") or "").strip()
    token_id = str(row.get("token_id") or "").strip()
    is_buy = _truthy(row.get("candidate_buy")) or _truthy(row.get("research_candidate_buy"))
    is_sell = _truthy(row.get("candidate_sell")) or _truthy(row.get("research_candidate_sell"))
    review = {column: row.get(column, "") for column in CANDIDATE_REVIEW_COLUMNS}
    review["review_status"] = "APPROVED"
    if is_buy and not is_sell:
        review["paper_action_approval"] = APPROVED_OPEN_BUY
        review["review_notes"] = EXPLICIT_OPEN_BUY_REVIEW_NOTES.get(
            (market_id, token_id),
            "Semantically valid research candidate approved for metadata-only open-buy readiness review.",
        )
        review["paper_action_notes"] = "Approved for future metadata-only paper candidate logging; no order execution."
    elif is_sell:
        review["paper_action_approval"] = BLOCKED_SELL_NO_POSITION
        review["review_notes"] = "Semantically valid research candidate."
        review["paper_action_notes"] = SELL_BLOCKED_NO_POSITION_NOTE
    else:
        review["paper_action_approval"] = ""
        review["paper_action_notes"] = "No paper action: row is not an open-buy candidate."
    return review


def _write_ordered_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in columns})


def _write_fair_value_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    all_columns = list(dict.fromkeys([*EXTERNAL_FAIR_VALUE_REQUIRED_COLUMNS, *(key for row in rows for key in row.keys())]))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=all_columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in all_columns})


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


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
        "fair_prob_source": FAIR_PROB_SOURCE_DIRECT,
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


def _external_group_complete_for_complement(external_rows: list[dict[str, Any]]) -> bool:
    if not external_rows or not all(bool(row.get("valid_market_group")) for row in external_rows):
        return False
    market_type = normalize_external_market_type(str(external_rows[0].get("market_type", "")))
    outcomes = {normalize_text(str(row.get("outcome", ""))) for row in external_rows if str(row.get("outcome", "")).strip()}
    if market_type == "1x2":
        has_draw = "draw" in outcomes
        team_like = [outcome for outcome in outcomes if outcome and outcome != "draw"]
        return has_draw and len(team_like) >= 2
    if market_type in {"two_way", "match_winner", "over_under", "to_advance", "next_goal"}:
        return len(outcomes) >= 2
    return False


def load_review_csv(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"review CSV not found: {source}")
    import csv

    with source.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def build_review_lookup(review_rows: list[dict[str, Any]]) -> dict[tuple[str, ...], dict[str, Any]]:
    lookup: dict[tuple[str, ...], dict[str, Any]] = {}
    for review in review_rows:
        normalized = {str(key): value for key, value in review.items()}
        for key in _review_keys(normalized):
            lookup[key] = normalized
    return lookup


def _review_keys(row: dict[str, Any]) -> list[tuple[str, ...]]:
    market_id = _norm_key(row.get("market_id") or row.get("pm_market_id"))
    token_id = _norm_key(row.get("token_id"))
    question = _norm_key(row.get("question") or row.get("pm_question"))
    outcome = _norm_key(row.get("outcome"))
    event = _norm_key(row.get("external_event_name") or row.get("event_name"))
    ext_outcome = _norm_key(row.get("external_outcome"))
    ext_type = _norm_key(row.get("external_market_type"))
    pm_line = _norm_line(row.get("pm_line") or row.get("line"))
    ext_line = _norm_line(row.get("external_line") or row.get("line"))
    keys = [(market_id, token_id, question, outcome, event, ext_type, ext_outcome, pm_line, ext_line)]
    if token_id:
        # Candidate-level reviews are token scoped. Do not add tokenless fallbacks;
        # otherwise a mismatched token in the review CSV could approve the wrong side.
        keys.extend(
            [
                (market_id, token_id, outcome),
                (token_id,),
            ]
        )
    else:
        keys.extend(
            [
                (market_id, question, outcome, event, ext_type, ext_outcome, pm_line, ext_line),
                (market_id, question, outcome),
            ]
        )
    return [key for key in keys if any(part for part in key)]


def _find_review(row: dict[str, Any], lookup: dict[tuple[str, ...], dict[str, Any]]) -> dict[str, Any] | None:
    if not lookup:
        return None
    review_probe = {
        "market_id": row.get("market_id"),
        "token_id": row.get("token_id"),
        "question": row.get("question"),
        "outcome": row.get("outcome"),
        "external_event_name": row.get("external_event_name"),
        "external_outcome": row.get("external_outcome"),
        "external_market_type": row.get("external_market_type"),
        "pm_line": row.get("pm_line"),
        "external_line": row.get("external_line"),
    }
    for key in _review_keys(review_probe):
        if key in lookup:
            return lookup[key]
    return None


def _apply_review_to_row(row: dict[str, Any], review_lookup: dict[tuple[str, ...], dict[str, Any]], config: EffectiveConfig) -> None:
    review = _find_review(row, review_lookup)
    if not review_lookup:
        row.setdefault("review_status", "PENDING")
        row.setdefault("review_notes", "")
        row.setdefault("paper_action_approval", "")
        row.setdefault("paper_action_notes", "")
        if row.get("candidate"):
            _append_warning(row, "MANUAL_REVIEW_REQUIRED")
        row["eligible_for_paper"] = False
        return
    if review is None:
        row["review_status"] = "MISSING"
        row["review_notes"] = ""
        row["paper_action_approval"] = ""
        row["paper_action_notes"] = ""
        if row.get("candidate"):
            _append_warning(row, "MANUAL_REVIEW_REQUIRED")
        row["eligible_for_paper"] = False
        return
    status = str(review.get("review_status") or review.get("status") or "").strip().upper()
    paper_action_approval = str(review.get("paper_action_approval") or "").strip().upper()
    row["review_status"] = status or "PENDING"
    row["review_notes"] = review.get("review_notes") or review.get("matching_notes") or review.get("notes") or ""
    row["paper_action_approval"] = paper_action_approval
    row["paper_action_notes"] = review.get("paper_action_notes") or ""
    if status != "APPROVED":
        row["eligible_for_paper"] = False
        if row.get("candidate"):
            _append_warning(row, "MANUAL_REVIEW_REQUIRED" if status in {"", "PENDING"} else "MANUAL_REVIEW_REJECTED")
        return
    if paper_action_approval != APPROVED_OPEN_BUY:
        row["eligible_for_paper"] = False
        if row.get("candidate_sell") or row.get("research_candidate_sell"):
            _append_warning(row, "SELL_REQUIRES_EXISTING_POSITION")
        return
    row["eligible_for_paper"] = bool(
        row.get("eligible_open_buy")
        and row.get("candidate_buy")
        and row.get("research_candidate_buy")
        and not row.get("candidate_sell")
        and not row.get("research_candidate_sell")
        and row.get("match_confidence") == "high"
        and row.get("match_decision") == "MATCH_HIGH_CONFIDENCE"
        and row.get("valid_market_group") is True
        and not row.get("rejection_reason")
        and row.get("best_bid") not in (None, "")
        and row.get("best_ask") not in (None, "")
        and (_float_or_none(row.get("spread")) is None or config.max_spread is None or _float_or_none(row.get("spread")) <= config.max_spread)
        and (_float_or_none(row.get("depth_top")) or 0.0) > 0
        and (_float_or_none(row.get("buy_net_edge")) or -1.0) >= config.min_edge_net
        and candidate_rejection_reason(row, config) == ""
        and bool(config.paper_mode)
        and not bool(config.live_trading_enabled)
    )


def _apply_candidate_warnings(row: dict[str, Any]) -> None:
    if normalize_external_market_type(str(row.get("market_type", ""))) == "over_under":
        _append_warning(row, "LINE_MATCH_REQUIRED")
    if row.get("research_candidate_sell"):
        _append_warning(row, "SELL_REQUIRES_EXISTING_POSITION")
        _append_warning(row, "POSSIBLE_COMPLEMENT_BUY_AVAILABLE")


def _append_warning(row: dict[str, Any], warning: str) -> None:
    existing = [part for part in str(row.get("candidate_warning") or "").split(";") if part]
    if warning not in existing:
        existing.append(warning)
    row["candidate_warning"] = ";".join(existing)


def fair_value_metrics(rows: list[dict[str, Any]], match_result: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, int]:
    match_result = match_result or {}
    research_rows = [row for row in rows if _is_research_candidate(row)]
    approved_rows = [row for row in research_rows if str(row.get("review_status", "")).upper() == "APPROVED"]
    approved_open_buy_rows = [row for row in approved_rows if str(row.get("paper_action_approval", "")).upper() == APPROVED_OPEN_BUY]
    ready_rows = eligible_for_paper_rows(rows)
    filter_summary = match_result.get("pm_universe_filter_summary") or {}
    return {
        "research_candidates": len(research_rows),
        "approved_candidates": len(approved_rows),
        "approved_matches": len(approved_rows),
        "approved_open_buy_candidates": len(approved_open_buy_rows),
        "eligible_for_paper": len(ready_rows),
        "eligible_for_paper_rows": len(ready_rows),
        "missing_manual_review": sum(1 for row in research_rows if str(row.get("review_status", "")).upper() in {"", "PENDING", "MISSING"}),
        "rejected_by_manual_review": sum(1 for row in research_rows if str(row.get("review_status", "")).upper() == "REJECTED"),
        "sell_candidates_blocked_no_position": sum(
            1
            for row in research_rows
            if (_truthy(row.get("research_candidate_sell")) or _truthy(row.get("candidate_sell")))
            and (str(row.get("paper_action_approval", "")).upper() == BLOCKED_SELL_NO_POSITION or not _truthy(row.get("eligible_close_sell")))
        ),
        "line_mismatch_rejections": sum(1 for item in match_result.get("possible_matches", []) if item.get("decision") == "REJECT_OVER_UNDER_LINE_MISMATCH")
        + sum(1 for row in rows if row.get("rejection_reason") == "REJECT_OVER_UNDER_LINE_MISMATCH"),
        "lost_due_to_line": sum(1 for item in match_result.get("possible_matches", []) if str(item.get("decision", "")).startswith("REJECT_OVER_UNDER_LINE")),
        "lost_due_to_time": sum(1 for item in match_result.get("possible_matches", []) if item.get("decision") == "REJECT_TIME_MISMATCH"),
        "lost_due_to_alias": sum(1 for item in match_result.get("possible_matches", []) if item.get("decision") == "REJECT_LOW_SCORE" and float(item.get("team_match_score") or 0.0) < 0.55),
        "lost_due_to_review_mismatch": sum(1 for row in research_rows if str(row.get("review_status", "")).upper() in {"", "PENDING", "MISSING"}),
        "actual_high_confidence_matches": sum(1 for item in match_result.get("matched", []) if item.get("decision") == "MATCH_HIGH_CONFIDENCE"),
        "high_confidence_like_from_diagnostics": sum(1 for item in match_result.get("possible_matches", []) if float(item.get("final_match_score") or 0.0) >= 0.85),
        "filtered_pm_markets": int(filter_summary.get("filtered_pm_markets") or 0),
        "pm_universe_filter_reason_counts": filter_summary.get("filter_reason_counts") or {},
        "filtered_out_by_market_type": filter_summary.get("filtered_out_by_market_type") or {},
        "filtered_out_by_market_subtype": filter_summary.get("filtered_out_by_market_subtype") or {},
        "pm_universe_supported_subtype_counts": filter_summary.get("supported_subtype_counts") or {},
        "pm_universe_unsupported_subtype_counts": filter_summary.get("unsupported_subtype_counts") or {},
        "unsupported_market_type_rejections": sum(1 for row in rows if row.get("rejection_reason") in {"MARKET_TYPE_NOT_ALLOWED", "SPREAD_NOT_SUPPORTED", "CORRECT_SCORE_NOT_SUPPORTED", "CORRECT_SCORE_NOT_SUPPORTED_YET"}),
        "unsupported_market_subtype_rejections": sum(1 for row in rows if row.get("rejection_reason") in {"UNSUPPORTED_MARKET_SUBTYPE", "UNSUPPORTED_PM_MARKET_SUBTYPE", "HALFTIME_NOT_SUPPORTED", "FIRST_HALF_NOT_SUPPORTED", "CORRECT_SCORE_NOT_SUPPORTED", "SPREAD_NOT_SUPPORTED", "PLAYER_MARKET_NOT_SUPPORTED", "MARKET_SUBTYPE_MISMATCH"}),
        "market_subtype_mismatch_rejections": sum(1 for item in match_result.get("possible_matches", []) if item.get("decision") == "MARKET_SUBTYPE_MISMATCH"),
        "halftime_not_supported_rejections": sum(1 for item in match_result.get("possible_matches", []) if item.get("decision") == "HALFTIME_NOT_SUPPORTED") + sum(1 for row in rows if row.get("rejection_reason") == "HALFTIME_NOT_SUPPORTED"),
        "blocked_high_edge_subtype_mismatch": sum(1 for row in rows if row.get("rejection_reason") in {"MARKET_SUBTYPE_MISMATCH", "HALFTIME_NOT_SUPPORTED", "FIRST_HALF_NOT_SUPPORTED", "UNSUPPORTED_PM_MARKET_SUBTYPE"} and (_float_or_none(row.get("buy_net_edge")) or 0.0) > 0),
        "supported_subtype_counts": dict(Counter(str(row.get("pm_market_subtype") or "unknown") for row in rows if str(row.get("rejection_reason") or "") not in {"HALFTIME_NOT_SUPPORTED", "FIRST_HALF_NOT_SUPPORTED", "UNSUPPORTED_PM_MARKET_SUBTYPE", "MARKET_SUBTYPE_MISMATCH"})),
        "unsupported_subtype_counts": dict(Counter(str(row.get("pm_market_subtype") or "unknown") for row in rows if str(row.get("rejection_reason") or "") in {"HALFTIME_NOT_SUPPORTED", "FIRST_HALF_NOT_SUPPORTED", "UNSUPPORTED_PM_MARKET_SUBTYPE", "MARKET_SUBTYPE_MISMATCH", "CORRECT_SCORE_NOT_SUPPORTED", "SPREAD_NOT_SUPPORTED"})),
        "fair_prob_resolved": sum(1 for row in rows if row.get("fair_prob") not in (None, "")),
        "fair_prob_missing": sum(1 for row in rows if row.get("fair_prob") in (None, "")),
        "fair_prob_direct": sum(1 for row in rows if row.get("fair_prob_derivation_status") == "DIRECT_OUTCOME_FOUND"),
        "fair_prob_complement": sum(1 for row in rows if row.get("fair_prob_derivation_status") == "COMPLEMENT_DERIVED_FROM_GROUP"),
    }


def _norm_key(value: Any) -> str:
    return str(value or "").strip().lower()


def _norm_line(value: Any) -> str:
    parsed = _float_or_none(value)
    return "" if parsed is None else f"{parsed:.2f}"


def _empty_snapshot_for_market(market: dict[str, Any]) -> dict[str, Any]:
    return {
        "market_id": market.get("market_id", ""),
        "token_id": "",
        "outcome": "",
        "question": market.get("question", ""),
        "sport": market.get("sport", "unknown"),
        "market_type": market.get("market_type", "unknown"),
        "pm_line": market.get("pm_line"),
        "pm_handicap": market.get("pm_handicap"),
        "pm_score_home": market.get("pm_score_home"),
        "pm_score_away": market.get("pm_score_away"),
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


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes", "y"}


def markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No rows._"
    columns = [
        "candidate",
        "eligible_for_paper",
        "rejection_reason",
        "candidate_warning",
        "market_id",
        "token_id",
        "question",
        "outcome",
        "pm_line",
        "external_line",
        "bookmaker",
        "external_outcome",
        "best_bid",
        "best_ask",
        "implied_prob_devigged",
        "buy_net_edge",
        "sell_net_edge",
        "spread",
        "depth_top",
        "match_confidence",
    ]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _markdown_table_with_columns(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


__all__ = [
    "ALLOWED_FAIR_VALUE_MARKET_TYPES",
    "DEFAULT_MAX_REASONABLE_OVERROUND",
    "EXTERNAL_FAIR_VALUE_REQUIRED_COLUMNS",
    "REJECTION_REASONS",
    "build_external_fair_value_rows",
    "candidate_rejection_reason",
    "fair_value_metrics",
    "fair_probability_for_snapshot",
    "load_review_csv",
    "render_external_fair_value_markdown",
    "save_external_fair_value_report",
]
