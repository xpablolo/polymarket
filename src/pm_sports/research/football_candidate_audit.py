"""Audit candidate rows from the football external fair-value report."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.loaders import write_rows_csv
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.research.football_matching import parse_datetime


def audit_football_candidates(fair_value_csv: str | Path, config: EffectiveConfig, data_dir: str | Path, *, universe_profile: str = "football_only", command: str = "audit-football-candidates") -> dict[str, Any]:
    source = Path(fair_value_csv)
    rows = _load_csv(source)
    audit_rows = [dict(row, suspicious_reasons=";".join(suspicious_reasons(row))) for row in rows]
    suspicious = [row for row in audit_rows if row.get("suspicious_reasons")]
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    csv_path = reports_dir / f"football_candidate_audit_{stamp}.csv"
    md_path = reports_dir / f"football_candidate_audit_{stamp}.md"
    meta_path = reports_dir / f"football_candidate_audit_{stamp}.meta.json"
    write_rows_csv(csv_path, audit_rows)
    metrics = audit_metrics(audit_rows)
    md_path.write_text(render_candidate_audit_markdown(audit_rows, metrics, source), encoding="utf-8")
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored external fair value CSV"],
        "command": command,
        "parameters": {"fair_value_csv": str(source)},
        "universe_profile": universe_profile,
        "filters_applied": {"football_only": universe_profile == "football_only"},
        "errors": [],
    }
    write_artifact_metadata(csv_path, row_count=len(audit_rows), run_meta=run_meta)
    write_artifact_metadata(md_path, row_count=len(audit_rows), run_meta=run_meta)
    meta = {"metrics": metrics, "source_csv": str(source), "csv": str(csv_path), "markdown": str(md_path), "generated_at": datetime.now(timezone.utc).isoformat()}
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    return {"csv": csv_path, "markdown": md_path, "meta_json": meta_path, "rows": audit_rows, "suspicious": suspicious, "metrics": metrics}


def suspicious_reasons(row: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    market_type = str(row.get("market_type") or row.get("pm_market_type") or "").lower()
    question = str(row.get("question") or "").lower()
    pm_line = _float_or_none(row.get("pm_line"))
    ext_line = _float_or_none(row.get("external_line"))
    is_candidate = _truthy(row.get("candidate"))
    if market_type == "over_under" and (pm_line is None or ext_line is None):
        reasons.append("MISSING_OVER_UNDER_LINE")
    if market_type == "over_under" and pm_line is not None and ext_line is not None and abs(pm_line - ext_line) > 0.01:
        reasons.append("OVER_UNDER_LINE_MISMATCH")
    if _truthy(row.get("candidate_sell")) and not _truthy(row.get("eligible_close_sell")):
        reasons.append("SELL_CANDIDATE_NO_POSITION")
    if market_type == "player_market" and "spread" in question:
        reasons.append("PLAYER_MARKET_SPREAD_TEXT")
    max_edge = max((_float_or_none(row.get("buy_net_edge")) or 0.0, _float_or_none(row.get("sell_net_edge")) or 0.0))
    if is_candidate and max_edge > 0.20:
        reasons.append("HUGE_EDGE_GT_20PP")
    if is_candidate and (_float_or_none(row.get("depth_top")) or 0.0) <= 0:
        reasons.append("DEPTH_TOO_LOW")
    timestamp = parse_datetime(row.get("timestamp") or row.get("external_timestamp") or row.get("odds_timestamp"))
    if timestamp and (datetime.now(timezone.utc) - timestamp).total_seconds() > 72 * 3600:
        reasons.append("STALE_EXTERNAL_ODDS_TIMESTAMP")
    if row.get("fair_prob_source") == "COMPLEMENT_OF_EXTERNAL_OUTCOME":
        reasons.append("COMPLEMENT_DERIVED")
    if _truthy(row.get("candidate")) and not _truthy(row.get("eligible_for_paper")) and str(row.get("review_status", "")).upper() in {"", "PENDING", "MISSING"}:
        reasons.append("MANUAL_REVIEW_REQUIRED")
    return reasons


def audit_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    reason_counter = Counter(reason for row in rows for reason in str(row.get("suspicious_reasons") or "").split(";") if reason)
    grouped_ou: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if str(row.get("market_type") or row.get("pm_market_type") or "").lower() == "over_under":
            grouped_ou[str(row.get("external_event_name") or row.get("question") or "")].add(str(row.get("pm_line") or row.get("external_line") or "missing"))
    research_candidates = [row for row in rows if _research_candidate(row)]
    missing_review = sum(1 for row in research_candidates if str(row.get("review_status") or "").strip().upper() in {"", "PENDING", "MISSING"})
    approved_candidates = sum(1 for row in research_candidates if str(row.get("review_status") or "").strip().upper() == "APPROVED")
    approved_action_signals = sum(1 for row in research_candidates if str(row.get("paper_action_approval") or "").strip().upper().startswith("APPROVED"))
    review_status_distribution = dict(Counter(str(row.get("review_status") or "MISSING").strip().upper() or "MISSING" for row in research_candidates))
    paper_action_approval_distribution = dict(Counter(str(row.get("paper_action_approval") or "NONE").strip().upper() or "NONE" for row in research_candidates))
    alerts: list[str] = []
    if (approved_candidates > 0 or approved_action_signals > 0) and missing_review == len(research_candidates):
        alerts.append("approved_matches >0 but missing_manual_review == research_candidates; possible group-level review join issue")
    return {
        "rows": len(rows),
        "research_candidates": len(research_candidates),
        "approved_candidates": approved_candidates,
        "eligible_for_paper": sum(1 for row in rows if _truthy(row.get("eligible_for_paper"))),
        "sell_blocked": sum(1 for row in research_candidates if (_truthy(row.get("candidate_sell")) or _truthy(row.get("research_candidate_sell"))) and not _truthy(row.get("eligible_close_sell"))),
        "missing_review": missing_review,
        "review_join_failures": missing_review,
        "review_status_distribution": review_status_distribution,
        "paper_action_approval_distribution": paper_action_approval_distribution,
        "alerts": alerts,
        "suspicious": sum(1 for row in rows if row.get("suspicious_reasons")),
        "over_under_groups": len(grouped_ou),
        "missing_lines": reason_counter["MISSING_OVER_UNDER_LINE"],
        "line_mismatch": reason_counter["OVER_UNDER_LINE_MISMATCH"],
        "sell_blocked_suspicious": reason_counter["SELL_CANDIDATE_NO_POSITION"],
        "complement_derived": reason_counter["COMPLEMENT_DERIVED"],
        "manual_review_required": reason_counter["MANUAL_REVIEW_REQUIRED"],
    }


def render_candidate_audit_markdown(rows: list[dict[str, Any]], metrics: dict[str, Any], source: Path) -> str:
    suspicious = [row for row in rows if row.get("suspicious_reasons")]
    candidates = [row for row in rows if _truthy(row.get("candidate"))]
    by_event_line = Counter((row.get("external_event_name") or row.get("question"), row.get("pm_line"), row.get("external_line")) for row in rows if str(row.get("market_type") or row.get("pm_market_type") or "").lower() == "over_under")
    lines = [
        "# Football candidate audit",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"source: `{source}`",
        "",
        "## Metrics",
        *[f"- {key}: {value}" for key, value in metrics.items()],
        "",
        "## Alerts",
        *([f"- {alert}" for alert in metrics.get("alerts", [])] or ["- none"]),
        "",
        "## O/U candidates grouped by event/line",
        *([f"- {event} pm_line={pm_line} external_line={external_line}: {count}" for (event, pm_line, external_line), count in by_event_line.items()] or ["- none"]),
        "",
        "## All candidates",
        _markdown_table(candidates[:50]),
        "",
        "## Suspicious candidates/rows",
        _markdown_table(suspicious[:50]),
        "",
        "Safety: audit/reporting only; no paper trades, no live trades, no orders, no wallet, no keys.",
        "",
    ]
    return "\n".join(lines)


def _load_csv(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"fair value CSV not found: {path}")
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No rows._"
    columns = ["suspicious_reasons", "candidate", "eligible_for_paper", "question", "outcome", "pm_line", "external_line", "best_bid", "best_ask", "implied_prob_devigged", "buy_net_edge", "sell_net_edge", "candidate_warning", "rejection_reason"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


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


def _research_candidate(row: dict[str, Any]) -> bool:
    return _truthy(row.get("candidate")) or _truthy(row.get("candidate_buy")) or _truthy(row.get("candidate_sell"))


__all__ = ["audit_football_candidates", "audit_metrics", "render_candidate_audit_markdown", "suspicious_reasons"]
