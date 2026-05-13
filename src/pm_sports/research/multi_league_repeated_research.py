"""Repeated multi-league research loop and diagnostics.

Read-only orchestration: provider odds + public PM market data + metadata reports.
No broker, orders, wallet, authenticated endpoints, or paper execution.
"""

from __future__ import annotations

import csv
import json
import shutil
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.research.consensus_fair_value_diagnostics import consensus_diagnostics
from pm_sports.research.multi_league_expansion import run_provider_real_lifecycle_multi
from pm_sports.research.provider_real_lifecycle import safety_flags
from pm_sports.research.threshold_sensitivity import fee_sensitivity_summary, threshold_sensitivity

ITERATION_COLUMNS = [
    "run_id",
    "iteration",
    "timestamp",
    "provider_rows",
    "provider_events",
    "valid_groups",
    "raw_pm_markets",
    "clean_pm_markets",
    "fair_value_rows",
    "high_confidence_matches",
    "fair_prob_resolved",
    "research_candidates",
    "would_open_buy_count",
    "positive_net_edge_below_threshold_count",
    "max_net_edge_after_fee",
    "avg_net_edge_after_fee",
    "best_question",
    "best_outcome",
    "best_market_type",
    "best_market_subtype",
    "best_bookmaker",
    "best_sport_key",
    "best_net_edge_after_fee",
    "preview_reason_counts",
    "error_status",
    "error_message",
]


@dataclass(slots=True)
class MultiLeagueRepeatedResearchResult:
    run_id: str
    iteration_rows: list[dict[str, Any]]
    preview_rows: list[dict[str, Any]]
    threshold_rows: list[dict[str, Any]]
    fee_summary: dict[str, Any]
    consensus_rows: list[dict[str, Any]]
    persistence_rows: list[dict[str, Any]]
    paths: dict[str, Path]
    metrics: dict[str, Any]


def run_multi_league_repeated_research(config: EffectiveConfig, args: dict[str, Any]) -> MultiLeagueRepeatedResearchResult:
    data_dir = config.resolved_data_dir()
    run_id = str(args.get("run_id") or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    iterations = max(1, int(args.get("iterations") or 1))
    interval = max(0.0, float(args.get("interval_seconds") or 0.0))
    skip_sleep = bool(args.get("skip_sleep_for_test", False))
    continue_on_error = bool(args.get("continue_on_error", True))

    processed_dir = data_dir / "processed" / "research_loops"
    processed_dir.mkdir(parents=True, exist_ok=True)
    iterations_csv = processed_dir / f"multi_league_loop_{run_id}_iterations.csv"
    jsonl_path = processed_dir / f"multi_league_loop_{run_id}.jsonl"

    iteration_rows: list[dict[str, Any]] = []
    all_preview_rows: list[dict[str, Any]] = []
    successful_results: list[dict[str, Any]] = []
    with jsonl_path.open("w", encoding="utf-8") as jsonl:
        for iteration in range(1, iterations + 1):
            timestamp = datetime.now(timezone.utc).isoformat()
            try:
                lifecycle_args = _lifecycle_args(args)
                result = run_provider_real_lifecycle_multi(config, lifecycle_args)
                metrics = result.get("metrics") or {}
                preview_rows = [dict(row, run_id=run_id, iteration=iteration, iteration_timestamp=timestamp) for row in (result.get("preview_rows") or [])]
                all_preview_rows.extend(preview_rows)
                successful_results.append(result)
                row = _iteration_summary(run_id, iteration, timestamp, metrics, preview_rows, error_status="OK", error_message="")
                jsonl.write(json.dumps({"iteration": iteration, "timestamp": timestamp, "metrics": metrics, "paths": {k: str(v) for k, v in (result.get("paths") or {}).items()}, "error": ""}, default=str, sort_keys=True) + "\n")
            except Exception as exc:  # noqa: BLE001 - loop must persist failed iteration state
                row = _iteration_summary(run_id, iteration, timestamp, {}, [], error_status="ERROR", error_message=f"{type(exc).__name__}: {exc}")
                jsonl.write(json.dumps({"iteration": iteration, "timestamp": timestamp, "error": row["error_message"]}, default=str, sort_keys=True) + "\n")
                if not continue_on_error:
                    iteration_rows.append(row)
                    break
            iteration_rows.append(row)
            if iteration < iterations and interval > 0 and not skip_sleep:
                time.sleep(interval)

    _write_csv(iterations_csv, iteration_rows, ITERATION_COLUMNS)
    threshold_rows = threshold_sensitivity(all_preview_rows)
    fee_summary = fee_sensitivity_summary(all_preview_rows)
    consensus_rows = consensus_diagnostics(_latest_external_rows(successful_results))
    persistence_rows = persistence_tracking(all_preview_rows)
    metrics = loop_metrics(iteration_rows, all_preview_rows, threshold_rows, fee_summary, consensus_rows, persistence_rows)
    paths = save_research_loop_report(
        run_id=run_id,
        iteration_rows=iteration_rows,
        preview_rows=all_preview_rows,
        threshold_rows=threshold_rows,
        fee_summary=fee_summary,
        consensus_rows=consensus_rows,
        persistence_rows=persistence_rows,
        metrics=metrics,
        config=config,
        data_dir=data_dir,
        parameters=_safe_args(args),
        processed_paths={"iterations_csv": iterations_csv, "jsonl": jsonl_path},
    )
    paths["iterations_csv"] = iterations_csv
    paths["jsonl"] = jsonl_path
    return MultiLeagueRepeatedResearchResult(run_id, iteration_rows, all_preview_rows, threshold_rows, fee_summary, consensus_rows, persistence_rows, paths, metrics)


def persistence_tracking(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[_opportunity_key(row)].append(row)
    output: list[dict[str, Any]] = []
    for key, group in groups.items():
        nets = [_float(row.get("net_edge_after_fee")) for row in group]
        nets = [value for value in nets if value is not None]
        positives = [value for value in nets if value > 0]
        timestamps = [str(row.get("iteration_timestamp") or row.get("timestamp") or "") for row in group if row.get("iteration_timestamp") or row.get("timestamp")]
        first = group[0]
        output.append(
            {
                "opportunity_key": key,
                "first_seen": min(timestamps) if timestamps else "",
                "last_seen": max(timestamps) if timestamps else "",
                "times_seen": len(group),
                "times_positive_net_edge": len(positives),
                "times_above_0_005": sum(1 for value in nets if value >= 0.005),
                "times_above_0_01": sum(1 for value in nets if value >= 0.010),
                "times_above_0_02": sum(1 for value in nets if value >= 0.020),
                "max_net_edge_after_fee": max(nets) if nets else None,
                "avg_net_edge_after_fee": (sum(nets) / len(nets)) if nets else None,
                "last_net_edge_after_fee": nets[-1] if nets else None,
                "persistence_score": len(positives) / len(group) if group else 0.0,
                "best_bookmaker": first.get("bookmaker", ""),
                "sport_key": first.get("sport_key", ""),
                "market_type": first.get("external_market_type") or first.get("market_type", ""),
                "market_subtype": first.get("pm_market_subtype") or first.get("external_market_subtype", ""),
                "question": first.get("question", ""),
                "outcome": first.get("outcome", ""),
            }
        )
    return sorted(output, key=lambda row: (float(row.get("persistence_score") or 0), float(row.get("max_net_edge_after_fee") or -999)), reverse=True)


def save_research_loop_report(
    *,
    run_id: str,
    iteration_rows: list[dict[str, Any]],
    preview_rows: list[dict[str, Any]],
    threshold_rows: list[dict[str, Any]],
    fee_summary: dict[str, Any],
    consensus_rows: list[dict[str, Any]],
    persistence_rows: list[dict[str, Any]],
    metrics: dict[str, Any],
    config: EffectiveConfig,
    data_dir: Path,
    parameters: dict[str, Any],
    processed_paths: dict[str, Path],
) -> dict[str, Path]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    reports_dir = profile_reports_dir(data_dir, "football_only")
    reports_dir.mkdir(parents=True, exist_ok=True)
    csv_path = reports_dir / f"multi_league_research_loop_{stamp}.csv"
    md_path = reports_dir / f"multi_league_research_loop_{stamp}.md"
    meta_path = reports_dir / f"multi_league_research_loop_{stamp}.meta.json"
    latest_csv = reports_dir / "multi_league_research_loop_latest.csv"
    latest_md = reports_dir / "multi_league_research_loop_latest.md"
    latest_meta = reports_dir / "multi_league_research_loop_latest.meta.json"
    top_rows = _top_rows(preview_rows, limit=50)
    _write_csv(csv_path, top_rows, _columns(top_rows) or ["empty"])
    shutil.copyfile(csv_path, latest_csv)
    md_path.write_text(render_research_loop_markdown(metrics, iteration_rows, top_rows, threshold_rows, fee_summary, consensus_rows, persistence_rows), encoding="utf-8")
    shutil.copyfile(md_path, latest_md)
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "run_id": run_id,
        "parameters": parameters,
        "metrics": metrics,
        "paths": {**{k: str(v) for k, v in processed_paths.items()}, "csv": str(csv_path), "markdown": str(md_path)},
        "safety_flags": safety_flags(config),
    }
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    shutil.copyfile(meta_path, latest_meta)
    run_meta = {"generated_at": meta["generated_at"], "config_hash": config.config_hash, "command": "multi-league-research-loop", "parameters": parameters, "source_endpoints": ["The Odds API read-only", "Polymarket public Gamma/CLOB read-only"], "errors": [row for row in iteration_rows if row.get("error_status") != "OK"], "safety_flags": safety_flags(config)}
    return {
        "csv": csv_path,
        "markdown": md_path,
        "meta_json": meta_path,
        "latest_csv": latest_csv,
        "latest_markdown": latest_md,
        "latest_meta_json": latest_meta,
        "csv_meta": write_artifact_metadata(csv_path, row_count=len(top_rows), run_meta=run_meta),
        "markdown_meta": write_artifact_metadata(md_path, row_count=len(top_rows), run_meta=run_meta),
    }


def render_research_loop_markdown(metrics: dict[str, Any], iteration_rows: list[dict[str, Any]], top_rows: list[dict[str, Any]], threshold_rows: list[dict[str, Any]], fee_summary: dict[str, Any], consensus_rows: list[dict[str, Any]], persistence_rows: list[dict[str, Any]]) -> str:
    return "\n".join(
        [
            "# Multi-league repeated research loop",
            "",
            "## A. Run summary",
            *[f"- {k}: {v}" for k, v in metrics.items()],
            "",
            "## Iterations",
            _md_table(iteration_rows, ITERATION_COLUMNS),
            "",
            "## B. Best opportunities top 50/current/positive below threshold/close to threshold",
            _md_table(top_rows, ["iteration", "sport_key", "external_market_type", "pm_market_subtype", "question", "outcome", "bookmaker", "net_edge_after_fee", "paper_preview_action", "paper_preview_reason"]),
            "",
            "## C. Threshold sensitivity",
            _md_table(threshold_rows, ["threshold", "would_open_buy_count_at_threshold", "avg_net_edge_at_threshold", "max_net_edge_at_threshold", "candidates_by_market_type", "candidates_by_sport_key", "candidates_by_bookmaker"]),
            "",
            "## D. Fee sensitivity",
            "```json\n" + json.dumps(fee_summary, indent=2, sort_keys=True, default=str) + "\n```",
            "",
            "## E. Bookmaker/consensus",
            _md_table(consensus_rows[:25], ["event_name", "market_type", "outcome", "bookmakers_count", "selected_bookmaker_fair", "pinnacle_fair", "lowest_overround_fair", "median_fair", "mean_fair", "fair_dispersion", "bookmaker_dependency_score"]),
            "",
            "## F. Persistence",
            _md_table(persistence_rows[:50], ["question", "outcome", "times_seen", "times_positive_net_edge", "times_above_0_02", "max_net_edge_after_fee", "avg_net_edge_after_fee", "persistence_score"]),
            "",
            "## G. Safety",
            "Read-only provider odds + public Polymarket market data only. No trading, orders, wallet, private keys, authenticated endpoints, broker, execution engine, live runner, or forward paper execution.",
        ]
    )


def loop_metrics(iteration_rows: list[dict[str, Any]], preview_rows: list[dict[str, Any]], threshold_rows: list[dict[str, Any]], fee_summary: dict[str, Any], consensus_rows: list[dict[str, Any]], persistence_rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok_rows = [row for row in iteration_rows if row.get("error_status") == "OK"]
    return {
        "iterations_requested": len(iteration_rows),
        "iterations_successful": len(ok_rows),
        "iterations_failed": len(iteration_rows) - len(ok_rows),
        "latest_provider_events": ok_rows[-1].get("provider_events") if ok_rows else 0,
        "latest_high_confidence_matches": ok_rows[-1].get("high_confidence_matches") if ok_rows else 0,
        "latest_research_candidates": ok_rows[-1].get("research_candidates") if ok_rows else 0,
        "latest_would_open_buy_count": ok_rows[-1].get("would_open_buy_count") if ok_rows else 0,
        "max_net_edge_seen": max([_float(row.get("net_edge_after_fee")) for row in preview_rows if _float(row.get("net_edge_after_fee")) is not None], default=None),
        "positive_rows_seen": sum(1 for row in preview_rows if (_float(row.get("net_edge_after_fee")) or 0.0) > 0),
        "threshold_0_02_count": next((row.get("would_open_buy_count_at_threshold") for row in threshold_rows if abs(float(row.get("threshold") or 0) - 0.02) < 1e-9), 0),
        "fee_opportunities_lost_due_to_fee": fee_summary.get("opportunities_lost_due_to_fee_0_to_0_03"),
        "consensus_groups": len(consensus_rows),
        "high_dispersion_consensus_groups": sum(1 for row in consensus_rows if row.get("high_dispersion")),
        "persistent_positive_edges": sum(1 for row in persistence_rows if int(row.get("times_positive_net_edge") or 0) >= 2),
        "one_shot_edges": sum(1 for row in persistence_rows if int(row.get("times_positive_net_edge") or 0) == 1),
    }


def _iteration_summary(run_id: str, iteration: int, timestamp: str, metrics: dict[str, Any], preview_rows: list[dict[str, Any]], *, error_status: str, error_message: str) -> dict[str, Any]:
    best = _top_rows(preview_rows, limit=1)
    best_row = best[0] if best else {}
    return {
        "run_id": run_id,
        "iteration": iteration,
        "timestamp": timestamp,
        "provider_rows": metrics.get("provider_rows", 0),
        "provider_events": metrics.get("provider_events", 0),
        "valid_groups": metrics.get("valid_groups", 0),
        "raw_pm_markets": metrics.get("raw_pm_markets", metrics.get("pm_markets", 0)),
        "clean_pm_markets": metrics.get("clean_pm_markets", 0),
        "fair_value_rows": metrics.get("fair_value_rows", 0),
        "high_confidence_matches": metrics.get("high_confidence_matches", metrics.get("actual_high_confidence_matches", 0)),
        "fair_prob_resolved": metrics.get("fair_prob_resolved", 0),
        "research_candidates": metrics.get("research_candidates", 0),
        "would_open_buy_count": metrics.get("would_open_buy", metrics.get("paper_preview_action_counts", {}).get("WOULD_OPEN_BUY", 0) if isinstance(metrics.get("paper_preview_action_counts"), dict) else 0),
        "positive_net_edge_below_threshold_count": metrics.get("positive_net_edge_below_threshold", 0),
        "max_net_edge_after_fee": metrics.get("max_net_edge_after_fee"),
        "avg_net_edge_after_fee": metrics.get("avg_net_edge_after_fee"),
        "best_question": best_row.get("question", ""),
        "best_outcome": best_row.get("outcome", ""),
        "best_market_type": best_row.get("external_market_type") or best_row.get("market_type", ""),
        "best_market_subtype": best_row.get("pm_market_subtype") or best_row.get("external_market_subtype", ""),
        "best_bookmaker": best_row.get("bookmaker", ""),
        "best_sport_key": best_row.get("sport_key", ""),
        "best_net_edge_after_fee": best_row.get("net_edge_after_fee", ""),
        "preview_reason_counts": json.dumps(metrics.get("paper_preview_counts", dict(Counter(str(row.get("paper_preview_reason") or "") for row in preview_rows))), sort_keys=True, default=str),
        "error_status": error_status,
        "error_message": error_message,
    }


def _lifecycle_args(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "provider": args.get("provider", "the_odds_api"),
        "mock_provider": bool(args.get("mock_provider", False)),
        "sport_keys": args.get("sport_keys"),
        "regions": args.get("regions"),
        "markets": args.get("markets"),
        "odds_format": args.get("odds_format"),
        "bookmaker_selection_mode": args.get("bookmaker_selection_mode"),
        "market_limit": args.get("market_limit", 1000),
        "orderbook_limit": args.get("orderbook_limit", 500),
        "ws_duration_seconds": args.get("ws_duration_seconds", 0),
        "ws_max_messages": args.get("ws_max_messages"),
        "max_tokens": args.get("max_tokens", 25),
        "enable_reconciliation": bool(args.get("enable_reconciliation", True)),
        "reconciliation_interval_seconds": args.get("reconciliation_interval_seconds"),
        "review_csv": args.get("review_csv"),
        "include_research_candidates": bool(args.get("include_research_candidates", False)),
        "track_high_confidence": bool(args.get("track_high_confidence", True)),
        "fallback_executable": bool(args.get("fallback_executable", True)),
        "min_edge_net": args.get("min_edge_net"),
        "max_spread": args.get("max_spread"),
        "dry_run": True,
    }


def _latest_external_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not results:
        return []
    collect = results[-1].get("collect") or {}
    validation = collect.get("validation") or {}
    return validation.get("rows") or collect.get("rows") or []


def _opportunity_key(row: dict[str, Any]) -> str:
    parts = [
        _norm(row.get("external_event_name") or row.get("question")),
        _norm(row.get("external_market_type") or row.get("market_type")),
        _norm(row.get("pm_market_subtype") or row.get("external_market_subtype")),
        _norm(row.get("outcome")),
        _norm(row.get("external_line") or row.get("pm_line")),
        _norm(row.get("sport_key")),
        _norm(row.get("token_id")),
    ]
    return "|".join(parts)


def _top_rows(rows: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: (_float(row.get("net_edge_after_fee")) if _float(row.get("net_edge_after_fee")) is not None else -999), reverse=True)[:limit]


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in columns})


def _columns(rows: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(key for row in rows for key in row.keys()))


def _md_table(rows: list[dict[str, Any]], cols: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(cols) + " |", "| " + " | ".join(["---"] * len(cols)) + " |"]
    for row in rows[:100]:
        lines.append("| " + " | ".join(str(row.get(col, ""))[:140].replace("|", "\\|") for col in cols) + " |")
    return "\n".join(lines)


def _safe_args(args: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (args or {}).items() if not any(bad in k.lower() for bad in ["api_key", "authorization", "bearer", "secret", "token"])}


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


__all__ = ["MultiLeagueRepeatedResearchResult", "run_multi_league_repeated_research", "persistence_tracking", "save_research_loop_report"]
