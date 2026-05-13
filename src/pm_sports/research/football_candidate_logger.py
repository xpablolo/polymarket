"""Metadata-only football candidate logger.

Refreshes public read-only CLOB order books for ready-for-paper candidates and
records candidate state over time. This module does not import or call broker,
backtest, paper trade, wallet, key, auth, or order-placement code.
"""

from __future__ import annotations

import csv
import json
import shutil
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy
from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.data.orderbook_store import parse_orderbook


CANDIDATE_LOG_COLUMNS = [
    "logged_at",
    "iteration",
    "question",
    "outcome",
    "market_id",
    "token_id",
    "best_bid",
    "best_ask",
    "mid",
    "spread",
    "depth_top",
    "bid_size",
    "ask_size",
    "implied_prob_devigged",
    "buy_net_edge",
    "is_still_candidate",
    "reason_if_not",
    "review_status",
    "paper_action_approval",
    "review_notes",
    "source_ready_csv",
    "orderbook_error",
]

READY_LATEST_NAME = "football_ready_for_paper_latest.csv"
READY_GLOB = "football_ready_for_paper_*.csv"


def run_football_candidate_log(
    *,
    ready_csv: str | Path,
    odds_csv: str | Path | None,
    review_csv: str | Path | None,
    iterations: int,
    interval_seconds: float,
    config: EffectiveConfig,
    client: Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    command: str = "football-candidate-log",
) -> dict[str, Any]:
    """Run metadata-only candidate logging against public read-only CLOB books."""
    data_dir = config.resolved_data_dir()
    resolved_ready_csv = resolve_ready_csv(ready_csv, data_dir)
    candidates = load_ready_candidates(resolved_ready_csv)
    if not candidates:
        raise ValueError(f"no eligible candidates found in {resolved_ready_csv}")
    effective_iterations = max(1, int(iterations))
    effective_interval = max(0.0, float(interval_seconds))
    clob = client or CLOBReadOnlyClient(
        config.clob_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=RetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )

    snapshots: list[dict[str, Any]] = []
    for iteration in range(1, effective_iterations + 1):
        for candidate in candidates:
            snapshots.append(log_candidate_snapshot(candidate, clob, config, iteration=iteration, source_ready_csv=resolved_ready_csv))
        if iteration < effective_iterations and effective_interval > 0:
            sleep_fn(effective_interval)

    paths = save_candidate_log_outputs(
        snapshots,
        candidates,
        config,
        data_dir,
        ready_csv=resolved_ready_csv,
        odds_csv=odds_csv,
        review_csv=review_csv,
        iterations=effective_iterations,
        interval_seconds=effective_interval,
        command=command,
    )
    metrics = candidate_log_metrics(snapshots, candidates_count=len(candidates), iterations=effective_iterations)
    return {"candidates": candidates, "snapshots": snapshots, "metrics": metrics, "paths": paths, "ready_csv": resolved_ready_csv}


def resolve_ready_csv(path: str | Path, data_dir: str | Path) -> Path:
    """Resolve ready CSV, safely creating latest alias from newest timestamp if requested."""
    requested = Path(path)
    if requested.exists():
        return requested
    if requested.name != READY_LATEST_NAME:
        raise FileNotFoundError(f"ready CSV not found: {requested}")
    reports_dir = requested.parent if requested.parent != Path(".") else profile_reports_dir(data_dir, "football_only")
    candidates = [
        item
        for item in sorted(reports_dir.glob(READY_GLOB))
        if item.name != READY_LATEST_NAME and item.is_file()
    ]
    if not candidates:
        raise FileNotFoundError(f"ready CSV latest alias not found and no timestamped ready CSV exists under {reports_dir}")
    latest = candidates[-1]
    requested.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(latest, requested)
    latest_meta = latest.with_name(f"{latest.name}.meta.json")
    requested_meta = requested.with_name(f"{requested.name}.meta.json")
    if latest_meta.exists():
        shutil.copyfile(latest_meta, requested_meta)
    return requested


def load_ready_candidates(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"ready CSV not found: {source}")
    with source.open("r", encoding="utf-8", newline="") as handle:
        rows = [dict(row) for row in csv.DictReader(handle)]
    if not rows:
        return []
    has_eligibility_column = "eligible_for_paper" in rows[0]
    candidates: list[dict[str, Any]] = []
    for row in rows:
        if has_eligibility_column and not _truthy(row.get("eligible_for_paper")):
            continue
        if not str(row.get("token_id") or "").strip():
            continue
        candidate = dict(row)
        candidate["implied_prob_devigged"] = _float_or_none(candidate.get("implied_prob_devigged"))
        candidate["best_ask"] = _float_or_none(candidate.get("best_ask"))
        candidate["buy_net_edge"] = _float_or_none(candidate.get("buy_net_edge"))
        candidates.append(candidate)
    return candidates


def log_candidate_snapshot(
    candidate: dict[str, Any],
    client: Any,
    config: EffectiveConfig,
    *,
    iteration: int,
    source_ready_csv: str | Path,
) -> dict[str, Any]:
    token_id = str(candidate.get("token_id") or "").strip()
    token_record = {
        "market_id": str(candidate.get("market_id") or ""),
        "token_id": token_id,
        "outcome": str(candidate.get("outcome") or ""),
        "question": str(candidate.get("question") or ""),
        "sport": "football",
        "market_type": str(candidate.get("external_market_type") or candidate.get("market_type") or "unknown"),
    }
    error = ""
    try:
        raw = client.get_order_book(token_id)
    except Exception as exc:  # read-only data logging must keep going across candidates
        raw = {}
        error = f"{type(exc).__name__}: {exc}"
    orderbook = parse_orderbook(raw, token_record=token_record)
    if error:
        orderbook["error"] = error
    fair_prob = _float_or_none(candidate.get("implied_prob_devigged"))
    best_ask = _float_or_none(orderbook.get("best_ask"))
    fee_slippage = float(config.fee_rate_default or 0.0) + float(config.slippage_buffer or 0.0)
    buy_net_edge = fair_prob - best_ask - fee_slippage if fair_prob is not None and best_ask is not None else None
    reason_if_not = candidate_state_reason(orderbook, buy_net_edge, config)
    return {
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "iteration": int(iteration),
        "question": candidate.get("question", ""),
        "outcome": candidate.get("outcome", ""),
        "market_id": candidate.get("market_id", ""),
        "token_id": token_id,
        "best_bid": orderbook.get("best_bid"),
        "best_ask": orderbook.get("best_ask"),
        "mid": orderbook.get("mid"),
        "spread": orderbook.get("spread"),
        "depth_top": orderbook.get("depth_top"),
        "bid_size": orderbook.get("bid_size"),
        "ask_size": orderbook.get("ask_size"),
        "implied_prob_devigged": fair_prob,
        "buy_net_edge": buy_net_edge,
        "is_still_candidate": reason_if_not == "",
        "reason_if_not": reason_if_not,
        "review_status": candidate.get("review_status", ""),
        "paper_action_approval": candidate.get("paper_action_approval", ""),
        "review_notes": candidate.get("review_notes", ""),
        "source_ready_csv": str(source_ready_csv),
        "orderbook_error": orderbook.get("error", ""),
    }


def candidate_state_reason(orderbook: dict[str, Any], buy_net_edge: float | None, config: EffectiveConfig) -> str:
    if orderbook.get("best_bid") in (None, "") or orderbook.get("best_ask") in (None, ""):
        return "NO_BID_ASK"
    spread = _float_or_none(orderbook.get("spread"))
    if config.max_spread is not None and spread is not None and spread > config.max_spread:
        return "SPREAD_TOO_WIDE"
    if (_float_or_none(orderbook.get("depth_top")) or 0.0) <= 0:
        return "ZERO_DEPTH"
    if buy_net_edge is None or buy_net_edge < config.min_edge_net:
        return "EDGE_TOO_SMALL"
    return ""


def save_candidate_log_outputs(
    snapshots: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    ready_csv: str | Path,
    odds_csv: str | Path | None,
    review_csv: str | Path | None,
    iterations: int,
    interval_seconds: float,
    command: str,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    processed_dir = data_dir / "processed" / "candidate_logs"
    reports_dir = profile_reports_dir(data_dir, "football_only")
    processed_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    processed_csv = processed_dir / f"football_candidate_log_{stamp}.csv"
    processed_jsonl = processed_dir / f"football_candidate_log_{stamp}.jsonl"
    report_csv = reports_dir / f"football_candidate_log_{stamp}.csv"
    report_md = reports_dir / f"football_candidate_log_{stamp}.md"
    report_meta = reports_dir / f"football_candidate_log_{stamp}.meta.json"

    _write_candidate_log_csv(processed_csv, snapshots)
    _write_candidate_log_jsonl(processed_jsonl, snapshots)
    _write_candidate_log_csv(report_csv, snapshots)
    metrics = candidate_log_metrics(snapshots, candidates_count=len(candidates), iterations=iterations)
    report_md.write_text(render_candidate_log_markdown(metrics, snapshots, config), encoding="utf-8")

    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["GET /book public read-only CLOB"],
        "command": command,
        "parameters": {
            "ready_csv": str(ready_csv),
            "odds_csv": str(odds_csv) if odds_csv else None,
            "review_csv": str(review_csv) if review_csv else None,
            "iterations": iterations,
            "interval_seconds": interval_seconds,
        },
        "universe_profile": "football_only",
        "filters_applied": {"eligible_for_paper": True, "football_only": True},
        "errors": [row for row in snapshots if row.get("orderbook_error")],
    }
    sidecars = {
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(snapshots), run_meta=run_meta),
        "processed_jsonl_meta": write_artifact_metadata(processed_jsonl, row_count=len(snapshots), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(snapshots), run_meta=run_meta),
        "report_md_meta": write_artifact_metadata(report_md, row_count=len(snapshots), run_meta=run_meta),
    }
    meta_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "metrics": metrics,
        "paths": {
            "processed_csv": str(processed_csv),
            "processed_jsonl": str(processed_jsonl),
            "report_csv": str(report_csv),
            "report_markdown": str(report_md),
        },
        "safety_flags": safety_flags(config),
        "source_endpoints": ["GET /book public read-only CLOB"],
        "parameters": run_meta["parameters"],
    }
    report_meta.write_text(json.dumps(meta_payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    return {
        "processed_csv": processed_csv,
        "processed_jsonl": processed_jsonl,
        "report_csv": report_csv,
        "report_markdown": report_md,
        "report_meta_json": report_meta,
        **sidecars,
    }


def candidate_log_metrics(snapshots: list[dict[str, Any]], *, candidates_count: int, iterations: int) -> dict[str, Any]:
    reason_counts = Counter(str(row.get("reason_if_not") or "STILL_CANDIDATE") for row in snapshots)
    latest_by_token: dict[str, dict[str, Any]] = {}
    for row in snapshots:
        latest_by_token[str(row.get("token_id") or "")] = row
    final_still = sum(1 for row in latest_by_token.values() if _truthy(row.get("is_still_candidate")))
    final_lost = len(latest_by_token) - final_still
    return {
        "candidates_tracked": int(candidates_count),
        "iterations": int(iterations),
        "snapshots_logged": len(snapshots),
        "still_candidate_snapshots": sum(1 for row in snapshots if _truthy(row.get("is_still_candidate"))),
        "lost_candidate_snapshots": sum(1 for row in snapshots if not _truthy(row.get("is_still_candidate"))),
        "final_still_candidates": final_still,
        "final_lost_candidates": final_lost,
        "reason_counts": dict(reason_counts),
        "orderbook_errors": sum(1 for row in snapshots if row.get("orderbook_error")),
    }


def render_candidate_log_markdown(metrics: dict[str, Any], snapshots: list[dict[str, Any]], config: EffectiveConfig) -> str:
    latest = list({str(row.get("token_id") or ""): row for row in snapshots}.values())
    lines = [
        "# Football candidate log",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "## Metrics",
        *[f"- {key}: {value}" for key, value in metrics.items()],
        "",
        "## Safety",
        *[f"- {key}: {value}" for key, value in safety_flags(config).items()],
        "",
        "## Latest candidate states",
        _markdown_table(latest, ["question", "outcome", "market_id", "token_id", "best_bid", "best_ask", "buy_net_edge", "depth_top", "is_still_candidate", "reason_if_not"]),
        "",
        "Safety: logging/research only; public read-only CLOB /book data; no trading, no live trades, no orders, no wallet, no keys, no authenticated endpoints.",
        "",
    ]
    return "\n".join(lines)


def safety_flags(config: EffectiveConfig) -> dict[str, Any]:
    return {
        "paper_mode": bool(config.paper_mode),
        "live_trading_enabled": bool(config.live_trading_enabled),
        "read_only_clob": True,
        "auth_required": False,
        "orders_enabled": False,
        "wallet_required": False,
        "broker_used": False,
        "paper_execution_used": False,
    }


def _write_candidate_log_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CANDIDATE_LOG_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in CANDIDATE_LOG_COLUMNS})


def _write_candidate_log_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")


def _markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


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


__all__ = [
    "CANDIDATE_LOG_COLUMNS",
    "candidate_log_metrics",
    "candidate_state_reason",
    "load_ready_candidates",
    "log_candidate_snapshot",
    "resolve_ready_csv",
    "run_football_candidate_log",
    "save_candidate_log_outputs",
]
