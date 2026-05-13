"""Constant local near-certain scanner loop.

Research-only: public Gamma + public CLOB reads through the existing scanner,
local terminal output, local artifacts, and optional local SQLite dedupe cache.
No trading, orders, wallet/private keys, auth endpoints, signing, paper broker,
backtest engine, Telegram, or external alerts.
"""

from __future__ import annotations

import csv
import json
import random
import shutil
import sys
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from pm_sports.config import EffectiveConfig
from pm_sports.research.near_certain.near_certain_alpha import (
    ALPHA_FAMILY_SUMMARY_COLUMNS,
    build_alpha_family_summary,
    write_alpha_family_summary_csv,
)
from pm_sports.research.near_certain.near_certain_cache import update_cache
from pm_sports.research.near_certain.near_certain_domains import DOMAIN_BREAKDOWN_COLUMNS, build_domain_breakdown, write_domain_breakdown_csv
from pm_sports.research.near_certain.near_certain_filters import load_near_certain_config
from pm_sports.research.near_certain.near_certain_ladders import LADDER_ANOMALY_COLUMNS, find_ladder_anomalies, write_ladder_anomalies_csv
from pm_sports.research.near_certain.near_certain_scanner import run_near_certain_scan
from pm_sports.research.near_certain.near_certain_sensitivity import (
    FILTER_SENSITIVITY_COLUMNS,
    build_filter_sensitivity,
    top_sensitivity_scenarios,
    write_filter_sensitivity_csv,
)

REJECTED_EXPORT_COLUMNS = [
    "market_id", "token_id", "question", "outcome", "best_ask", "reason", "category", "tags",
    "end_time", "spread", "depth_top", "volume", "liquidity", "risk_flags",
]
REJECTED_EXAMPLE_COLUMNS = [
    "run_id", "iteration", "timestamp", "rejection_reason", "market_id", "token_id", "question",
    "outcome", "category", "tags", "best_bid", "best_ask", "spread", "depth_top", "volume_24h",
    "liquidity", "end_time", "hours_to_expiry", "days_to_expiry", "gross_return_if_correct",
    "estimated_fee", "net_return_if_correct", "net_return_per_day", "confidence_score_if_computed",
    "risk_flags", "why_rejected_detail",
]
CANDIDATE_HISTORY_COLUMNS = [
    "run_id", "iteration", "timestamp", "market_id", "token_id", "question", "outcome", "status", "recommendation",
    "best_ask", "best_bid", "spread", "depth_top", "net_return_if_correct", "net_return_per_day",
    "confidence_score", "resolution_risk_score", "risk_flags", "alpha_family", "hours_to_expiry", "first_seen", "times_seen",
    "ask_change", "net_return_change", "score_change",
]
ITERATION_SUMMARY_COLUMNS = [
    "run_id", "iteration", "timestamp", "status", "runtime_seconds", "markets_requested", "markets_downloaded",
    "pages_fetched", "next_cursor_end_status", "partial_scan", "orderbook_tokens_checked",
    "candidates", "new", "active", "disappeared", "improved", "worsened", "books_success", "books_failed", "errors",
]
REJECTED_SUMMARY_COLUMNS = ["reason", "total_count", "avg_count_per_iteration", "max_count_in_iteration", "first_seen_iteration", "last_seen_iteration"]
WATCH_COLUMNS = [
    "status", "market_id", "token_id", "outcome", "question", "first_seen", "last_seen", "times_seen",
    "first_ask", "last_ask", "price_change", "best_net_return", "last_net_return", "net_return_change",
    "best_confidence_score", "last_confidence_score", "score_change", "best_recommendation",
    "last_recommendation", "recommendation_change", "already_seen_recently", "should_alert",
]


@dataclass
class CandidateTracker:
    market_id: str
    token_id: str
    outcome: str
    question: str = ""
    first_seen: str = ""
    last_seen: str = ""
    times_seen: int = 0
    first_ask: float | None = None
    last_ask: float | None = None
    best_net_return: float | None = None
    last_net_return: float | None = None
    best_confidence_score: float | None = None
    last_confidence_score: float | None = None
    best_recommendation: str = ""
    last_recommendation: str = ""
    status: str = "NEW"
    price_change: float | None = None
    net_return_change: float | None = None
    score_change: float | None = None
    recommendation_change: bool = False
    already_seen_recently: bool = False
    should_alert: bool = True
    row: dict[str, Any] = field(default_factory=dict)

    def as_row(self) -> dict[str, Any]:
        data = self.__dict__.copy()
        data.pop("row", None)
        return data


@dataclass
class NearCertainWatchState:
    run_id: str
    started_at: str
    iterations_completed: int = 0
    seen_candidates: dict[str, CandidateTracker] = field(default_factory=dict)
    previous_candidates: dict[str, dict[str, Any]] = field(default_factory=dict)
    latest_candidates: dict[str, dict[str, Any]] = field(default_factory=dict)
    total_candidates_seen: int = 0
    total_new_candidates: int = 0
    total_high_confidence_seen: int = 0
    total_watch_seen: int = 0
    total_errors: int = 0
    session_name: str = ""
    planned_duration_seconds: float | None = None
    iterations_planned: int | None = None
    interval_seconds: float = 0.0
    candidates_history: list[dict[str, Any]] = field(default_factory=list)
    rejected_counts_by_iteration: list[Counter] = field(default_factory=list)
    rejected_examples: list[dict[str, Any]] = field(default_factory=list)
    rejected_example_counts: Counter = field(default_factory=Counter)
    observed_rows: list[dict[str, Any]] = field(default_factory=list)
    alpha_family_counts_by_iteration: list[Counter] = field(default_factory=list)
    scan_report_paths: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    health_warnings: list[str] = field(default_factory=list)
    improved_events: int = 0
    worsened_events: int = 0


@dataclass
class NearCertainWatchResult:
    state: NearCertainWatchState
    iterations: list[dict[str, Any]]
    paths: dict[str, Path]
    summary: dict[str, Any]


def run_near_certain_watch(
    config: EffectiveConfig,
    args: Any,
    *,
    scanner: Callable[..., dict[str, Any]] | None = None,
    sleeper: Callable[[float], None] | None = None,
    print_final: bool = True,
) -> NearCertainWatchResult:
    """Run repeated near-certain scans and persist watch/session artifacts."""
    scanner = scanner or run_near_certain_scan
    sleeper = sleeper or time.sleep
    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    started_at = datetime.now(timezone.utc)
    state = NearCertainWatchState(run_id=run_id, started_at=started_at.isoformat())
    state.session_name = str(getattr(args, "session_name", "") or "local-watch")
    state.interval_seconds = float(getattr(args, "interval_seconds", 0) or 0)
    duration_seconds = _duration_seconds(args)
    state.planned_duration_seconds = duration_seconds
    run_forever = bool(getattr(args, "run_forever", False))
    target_iterations = _target_iterations(args, duration_seconds)
    state.iterations_planned = target_iterations
    data_dir = config.resolved_data_dir()
    log_path = data_dir / "processed" / "near_certain" / f"near_certain_watch_{run_id}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    report_dir = data_dir / "reports" / "near_certain"
    report_dir.mkdir(parents=True, exist_ok=True)
    errors_path = report_dir / "sessions" / run_id / "errors.jsonl"
    errors_path.parent.mkdir(parents=True, exist_ok=True)
    iterations: list[dict[str, Any]] = []
    interrupted = False
    continue_on_error = bool(getattr(args, "continue_on_error", True))

    _print_session_header(state, args)
    try:
        idx = 0
        while run_forever or idx < max(0, target_iterations or 0):
            if duration_seconds is not None and not run_forever and idx > 0:
                if (datetime.now(timezone.utc) - started_at).total_seconds() >= duration_seconds:
                    break
            idx += 1
            timestamp = datetime.now(timezone.utc)
            started = time.monotonic()
            try:
                if _should_refresh(args):
                    print("\033c", end="")
                    _print_session_header(state, args)
                scan = scanner(config=config, **_scan_kwargs(args))
                runtime = time.monotonic() - started
                rejected_rows = scan.get("rejected_rows", [])
                rejected_path = _write_rejected(rejected_rows, config) if bool(getattr(args, "save_rejected", False)) else None
                changes = _update_state(state, scan.get("rows", []), timestamp)
                _mark_high_volume_stale_price(changes)
                state.improved_events += len(changes["improved"])
                state.worsened_events += len(changes["worsened"])
                _record_candidate_history(state, idx, timestamp, changes)
                _record_observed_rows(state, idx, timestamp, scan.get("rows", []), rejected_rows)
                _record_rejected_examples(state, idx, timestamp, rejected_rows, int(getattr(args, "rejected_examples_per_reason", 10) or 10))
                state.rejected_counts_by_iteration.append(_rejection_counter(rejected_rows))
                state.alpha_family_counts_by_iteration.append(_alpha_family_counter(scan.get("rows", []), rejected_rows))
                state.scan_report_paths.append({k: str(v) for k, v in scan.get("paths", {}).items()})
                health = _health(scan, runtime, None)
                warnings = _health_warnings(scan, runtime, args, health, iterations, changes)
                state.health_warnings.extend(warnings)
                metrics = {**scan.get("metrics", {}), "runtime_seconds": round(runtime, 3), **health, "health_warnings": warnings}
                iteration = {
                    "run_id": state.run_id,
                    "iteration": idx,
                    "timestamp": timestamp.isoformat(),
                    "status": "ok",
                    "metrics": metrics,
                    "changes": _changes_summary(changes),
                    "paths": {k: str(v) for k, v in scan.get("paths", {}).items()},
                    "rejected_path": str(rejected_path) if rejected_path else None,
                    "top": _top_summary(scan.get("rows", []), int(getattr(args, "print_top_n", 10) or 10)),
                }
                iterations.append(iteration)
                state.iterations_completed += 1
                _append_jsonl(log_path, iteration)
                _print_iteration(state, iteration, scan, changes, args)
            except KeyboardInterrupt:
                interrupted = True
                break
            except Exception as exc:
                runtime = time.monotonic() - started
                state.total_errors += 1
                error = {"iteration": idx, "timestamp": timestamp.isoformat(), "type": type(exc).__name__, "message": str(exc)}
                state.errors.append(error)
                _append_jsonl(errors_path, error)
                iteration = {
                    "run_id": state.run_id,
                    "iteration": idx,
                    "timestamp": timestamp.isoformat(),
                    "status": "error",
                    "metrics": {"runtime_seconds": round(runtime, 3), "gamma_status": "unknown", "clob_status": "unknown", "markets_downloaded": 0, "orderbook_tokens_checked": 0, "books_success": 0, "books_failed": 0, "errors": 1},
                    "changes": {"new": 0, "active": 0, "disappeared": 0, "improved": 0, "worsened": 0, "changed": 0},
                    "error": error,
                    "top": [],
                }
                iterations.append(iteration)
                _append_jsonl(log_path, iteration)
                print(f"ERROR iter={idx}: {type(exc).__name__}: {exc}")
                if not continue_on_error:
                    raise
            if run_forever or idx < max(0, target_iterations or 0):
                delay = _delay(args)
                if delay > 0:
                    if not bool(getattr(args, "compact", False)):
                        print(f"Next scan in {delay:.0f}s")
                    try:
                        _sleep_with_status(delay, args, sleeper)
                    except KeyboardInterrupt:
                        interrupted = True
                        break
    except KeyboardInterrupt:
        interrupted = True

    summary, paths = _finalize(state, iterations, config, log_path, interrupted=interrupted, args=args)
    if print_final:
        _print_final(
            summary,
            paths,
            show_final_table=bool(getattr(args, "show_final_table", True)),
            show_alpha_families=bool(getattr(args, "show_alpha_families", False)),
            show_sensitivity_summary=bool(getattr(args, "show_sensitivity_summary", False)),
        )
    return NearCertainWatchResult(state=state, iterations=iterations, paths=paths, summary=summary)

def _scan_kwargs(args: Any) -> dict[str, Any]:
    return {
        "market_limit": int(getattr(args, "market_limit", 3000)),
        "orderbook_limit": int(getattr(args, "orderbook_limit", 500)),
        "min_price": float(getattr(args, "min_price", 0.97)),
        "max_price": float(getattr(args, "max_price", 0.995)),
        "min_volume": float(getattr(args, "min_volume", 10000.0)),
        "max_days_to_expiry": float(getattr(args, "max_days_to_expiry", 14.0)),
        "min_net_return": float(getattr(args, "min_net_return", 0.005)),
        "disable_cache": bool(getattr(args, "disable_cache", False)),
        "dedupe_window_hours": float(getattr(args, "cache_window_hours", getattr(args, "dedupe_window_hours", 48.0))),
        "full_scan": bool(getattr(args, "full_scan", False)),
        "max_pages": getattr(args, "max_pages", None),
        "page_size": int(getattr(args, "page_size", 100) or 100),
        "rate_limit_sleep_ms": int(getattr(args, "rate_limit_sleep_ms", 0) or 0),
        "mock": bool(getattr(args, "mock", False)),
    }


def _key(row: dict[str, Any]) -> str:
    return "|".join([str(row.get("market_id") or ""), str(row.get("token_id") or ""), str(row.get("outcome") or "")])


def _update_state(state: NearCertainWatchState, rows: list[dict[str, Any]], now: datetime) -> dict[str, list[CandidateTracker]]:
    previous = state.latest_candidates
    current = {_key(r): dict(r) for r in rows if _key(r).replace("|", "")}
    state.previous_candidates = previous
    state.latest_candidates = current
    changes: dict[str, list[CandidateTracker]] = {"new": [], "active": [], "disappeared": [], "improved": [], "worsened": [], "changed": []}
    now_s = now.isoformat()
    for key, row in current.items():
        ask = _num(row.get("best_ask"))
        net = _num(row.get("net_return_if_correct"))
        score = _num(row.get("confidence_score"))
        rec = str(row.get("recommendation") or "")
        cache_status = str(row.get("cache_status") or "")
        tracker = state.seen_candidates.get(key)
        if tracker is None:
            tracker = CandidateTracker(
                market_id=str(row.get("market_id") or ""), token_id=str(row.get("token_id") or ""),
                outcome=str(row.get("outcome") or ""), question=str(row.get("question") or ""),
                first_seen=now_s, first_ask=ask, best_net_return=net, best_confidence_score=score,
                best_recommendation=rec, status="NEW",
            )
            state.seen_candidates[key] = tracker
            state.total_new_candidates += 1
            changes["new"].append(tracker)
        else:
            tracker.status = "ACTIVE"
            changes["active"].append(tracker)
        old = previous.get(key, {})
        old_net = _num(old.get("net_return_if_correct"))
        old_score = _num(old.get("confidence_score"))
        old_ask = _num(old.get("best_ask"))
        old_rec = str(old.get("recommendation") or "")
        tracker.last_seen = now_s
        tracker.times_seen += 1
        tracker.last_ask = ask
        tracker.last_net_return = net
        tracker.last_confidence_score = score
        tracker.last_recommendation = rec
        tracker.best_net_return = _max_num(tracker.best_net_return, net)
        tracker.best_confidence_score = _max_num(tracker.best_confidence_score, score)
        if tracker.best_recommendation != "HIGH_CONFIDENCE_RESEARCH" and rec:
            tracker.best_recommendation = rec
        tracker.price_change = _diff(ask, old_ask)
        tracker.net_return_change = _diff(net, old_net)
        tracker.score_change = _diff(score, old_score)
        tracker.recommendation_change = bool(old_rec and rec and old_rec != rec)
        tracker.already_seen_recently = cache_status in {"repeat_within_window", "SEEN_RECENTLY"} or bool(row.get("already_seen_recently"))
        tracker.should_alert = not tracker.already_seen_recently
        row["status"] = tracker.status
        tracker.row = row
        if key in previous:
            if (tracker.net_return_change or 0) > 0 or (tracker.score_change or 0) > 0:
                tracker.status = "IMPROVED"
                row["status"] = tracker.status
                changes["improved"].append(tracker)
            elif (tracker.net_return_change or 0) < 0 or (tracker.score_change or 0) < 0:
                tracker.status = "WORSENED"
                row["status"] = tracker.status
                changes["worsened"].append(tracker)
        changes["changed"].append(tracker)
    for key, old in previous.items():
        if key not in current:
            tracker = state.seen_candidates.get(key)
            if tracker:
                tracker.status = "DISAPPEARED"
                tracker.last_seen = now_s
                changes["disappeared"].append(tracker)
    state.total_candidates_seen = len(state.seen_candidates)
    state.total_high_confidence_seen = sum(1 for c in state.seen_candidates.values() if c.best_recommendation == "HIGH_CONFIDENCE_RESEARCH" or c.last_recommendation == "HIGH_CONFIDENCE_RESEARCH")
    state.total_watch_seen = sum(1 for c in state.seen_candidates.values() if c.best_recommendation == "WATCH" or c.last_recommendation == "WATCH")
    return changes


def _health(scan: dict[str, Any], runtime: float, exc: Exception | None) -> dict[str, Any]:
    metrics = scan.get("metrics", {}) if scan else {}
    errors = scan.get("meta", {}).get("errors", []) if scan else []
    books_checked = int(metrics.get("orderbook_tokens_checked") or 0)
    error_stages = Counter(str(e.get("stage") or "unknown") for e in errors if isinstance(e, dict))
    return {
        "gamma_status": "error" if error_stages.get("gamma_markets") or exc else "ok",
        "clob_status": "partial_error" if error_stages.get("clob_book") else ("error" if exc else "ok"),
        "books_success": max(0, books_checked - int(error_stages.get("clob_book", 0))),
        "books_failed": int(error_stages.get("clob_book", 0)),
        "http_or_rate_errors": [e for e in errors if "429" in str(e) or "rate" in str(e).lower() or "http" in str(e).lower()],
    }


def _write_rejected(rows: list[dict[str, Any]], config: EffectiveConfig) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = config.resolved_data_dir() / "reports" / "near_certain" / "rejected" / f"near_certain_rejected_{stamp}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    full_cols = list(dict.fromkeys(REJECTED_EXPORT_COLUMNS + sorted({k for r in rows for k in r.keys()})))
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=full_cols, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            out = dict(row)
            out["reason"] = out.get("rejection_reason") or out.get("filter_reason") or ""
            writer.writerow(out)
    return path


def _finalize(state: NearCertainWatchState, iterations: list[dict[str, Any]], config: EffectiveConfig, log_path: Path, *, interrupted: bool, args: Any | None = None) -> tuple[dict[str, Any], dict[str, Path]]:
    ended = datetime.now(timezone.utc)
    started = _parse_dt(state.started_at) or ended
    candidates = list(state.seen_candidates.values())
    best = max(candidates, key=lambda c: ((c.best_net_return or -999), (c.best_confidence_score or -999)), default=None)
    successful = sum(1 for i in iterations if i.get("status") == "ok")
    failed = sum(1 for i in iterations if i.get("status") == "error")
    actual_duration = round((ended - started).total_seconds(), 3)
    persistent_threshold = max(2, int((successful * _persistent_seen_fraction(config) + 0.999999))) if successful else 2
    persistent = [c for c in candidates if c.times_seen >= persistent_threshold]
    one_shot = [c for c in candidates if c.times_seen == 1]
    metrics_list = [i.get("metrics", {}) for i in iterations]
    total_markets = sum(int(m.get("markets_downloaded") or 0) for m in metrics_list)
    total_markets_requested = sum(int(m.get("markets_requested") or 0) for m in metrics_list)
    total_pages_fetched = sum(int(m.get("pages_fetched") or 0) for m in metrics_list)
    total_books = sum(int(m.get("orderbook_tokens_checked") or 0) for m in metrics_list)
    rejected_summary = _rejected_summary_rows(state.rejected_counts_by_iteration)
    final_candidates = _final_candidate_rows(candidates, persistent_threshold)
    nc_config = _near_certain_cfg_from_args(config, args)
    filter_sensitivity_rows = build_filter_sensitivity(state.observed_rows, nc_config)
    filter_sensitivity_top = top_sensitivity_scenarios(filter_sensitivity_rows)
    ladder_anomaly_rows = find_ladder_anomalies(state.observed_rows)
    domain_breakdown_rows = build_domain_breakdown(state.observed_rows)
    alpha_family_summary_rows = build_alpha_family_summary([*state.observed_rows, *ladder_anomaly_rows])
    summary = {
        "run_id": state.run_id,
        "session_name": state.session_name,
        "started_at": state.started_at,
        "ended_at": ended.isoformat(),
        "planned_duration_seconds": state.planned_duration_seconds,
        "actual_duration_seconds": actual_duration,
        "duration_seconds": actual_duration,
        "interval_seconds": state.interval_seconds,
        "iterations_planned": state.iterations_planned,
        "iterations_completed": state.iterations_completed,
        "successful_iterations": successful,
        "failed_iterations": failed,
        "interrupted": interrupted,
        "total_markets_downloaded": total_markets,
        "total_markets_requested": total_markets_requested,
        "total_pages_fetched": total_pages_fetched,
        "partial_scan_iterations": sum(1 for m in metrics_list if bool(m.get("partial_scan"))),
        "avg_markets_downloaded": round(total_markets / successful, 3) if successful else 0,
        "total_books_checked": total_books,
        "avg_books_checked": round(total_books / successful, 3) if successful else 0,
        "total_unique_candidates_seen": len(candidates),
        "max_candidates_in_iteration": max([int(m.get("candidates") or 0) for m in metrics_list], default=0),
        "total_new_candidates": state.total_new_candidates,
        "total_disappeared_candidates": sum(int(i.get("changes", {}).get("disappeared") or 0) for i in iterations),
        "total_improved_events": state.improved_events,
        "total_worsened_events": state.worsened_events,
        "high_confidence_seen": state.total_high_confidence_seen,
        "watch_seen": state.total_watch_seen,
        "review_seen": sum(1 for c in candidates if c.best_recommendation == "REVIEW_MANUALLY" or c.last_recommendation == "REVIEW_MANUALLY"),
        "best_candidate_overall": best.as_row() if best else None,
        "best_net_return_seen": max([c.best_net_return for c in candidates if c.best_net_return is not None], default=None),
        "best_confidence_seen": max([c.best_confidence_score for c in candidates if c.best_confidence_score is not None], default=None),
        "candidates_seen_multiple_times": sum(1 for c in candidates if c.times_seen > 1),
        "persistent_candidates": len(persistent),
        "one_shot_candidates": len(one_shot),
        "top_rejection_reasons_over_session": rejected_summary[:10],
        "final_candidates": final_candidates,
        "filter_sensitivity_top": filter_sensitivity_top,
        "ladder_anomalies_count": len(ladder_anomaly_rows),
        "ladder_anomalies_top": ladder_anomaly_rows[:20],
        "domain_breakdown": domain_breakdown_rows,
        "alpha_family_summary": alpha_family_summary_rows,
        "error_summary": dict(Counter(e.get("type", "unknown") for e in state.errors)),
        "health_warnings": dict(Counter(state.health_warnings)),
        "artifacts": {"log_jsonl": str(log_path)},
        "safety": "research-only public/read-only Gamma+CLOB data; no credential material/auth/trading/orders/wallet/signing/broker/paper/Telegram/alerts",
    }
    stamp = ended.strftime("%Y%m%dT%H%M%SZ")
    report_dir = config.resolved_data_dir() / "reports" / "near_certain"
    session_dir = report_dir / "sessions" / state.run_id
    latest_session_dir = report_dir / "sessions" / "latest"
    session_dir.mkdir(parents=True, exist_ok=True)
    latest_session_dir.mkdir(parents=True, exist_ok=True)
    export_session_summary = bool(getattr(args, "export_session_summary", True))

    csv_path = report_dir / f"near_certain_watch_{stamp}.csv"
    md_path = report_dir / f"near_certain_watch_{stamp}.md"
    meta_path = report_dir / f"near_certain_watch_{stamp}.meta.json"
    latest_csv = report_dir / "near_certain_watch_latest.csv"
    latest_md = report_dir / "near_certain_watch_latest.md"
    latest_meta = report_dir / "near_certain_watch_latest.meta.json"
    session_md = session_dir / "session_summary.md"
    session_csv = session_dir / "session_summary.csv"
    session_meta = session_dir / "session_summary.meta.json"
    iteration_csv = session_dir / "iteration_summaries.csv"
    history_csv = session_dir / "candidates_history.csv"
    rejected_csv = session_dir / "rejected_summary.csv"
    rejected_examples_csv = session_dir / "rejected_examples.csv"
    filter_sensitivity_csv = session_dir / "filter_sensitivity.csv"
    ladder_anomalies_csv = session_dir / "ladder_anomalies.csv"
    domain_breakdown_csv = session_dir / "domain_breakdown.csv"
    alpha_family_summary_csv = session_dir / "alpha_family_summary.csv"
    errors_jsonl = session_dir / "errors.jsonl"
    artifacts_index = session_dir / "artifacts_index.json"

    _write_watch_csv(csv_path, candidates)
    if export_session_summary:
        _write_summary_csv(session_csv, summary)
    _write_iteration_summaries(iteration_csv, state.run_id, iterations)
    _write_candidate_history(history_csv, state.candidates_history)
    _write_rejected_summary(rejected_csv, rejected_summary)
    _write_rejected_examples(rejected_examples_csv, state.rejected_examples)
    write_filter_sensitivity_csv(filter_sensitivity_csv, filter_sensitivity_rows)
    write_ladder_anomalies_csv(ladder_anomalies_csv, ladder_anomaly_rows)
    write_domain_breakdown_csv(domain_breakdown_csv, domain_breakdown_rows)
    write_alpha_family_summary_csv(alpha_family_summary_csv, alpha_family_summary_rows)
    if not errors_jsonl.exists():
        errors_jsonl.write_text("", encoding="utf-8")
    rendered_md = _render_watch_md(summary, candidates, iterations)
    if export_session_summary:
        session_md.write_text(rendered_md, encoding="utf-8")
    md_path.write_text(rendered_md, encoding="utf-8")

    paths = {
        "csv": csv_path, "md": md_path, "meta_json": meta_path,
        "latest_csv": latest_csv, "latest_md": latest_md, "latest_meta_json": latest_meta,
        "log_jsonl": log_path,
        "session_dir": session_dir, "session_summary_md": session_md, "session_summary_csv": session_csv,
        "session_summary_meta_json": session_meta, "iteration_summaries_csv": iteration_csv,
        "candidates_history_csv": history_csv, "rejected_summary_csv": rejected_csv,
        "rejected_examples_csv": rejected_examples_csv, "filter_sensitivity_csv": filter_sensitivity_csv,
        "ladder_anomalies_csv": ladder_anomalies_csv, "domain_breakdown_csv": domain_breakdown_csv,
        "alpha_family_summary_csv": alpha_family_summary_csv,
        "errors_jsonl": errors_jsonl, "artifacts_index_json": artifacts_index,
    }
    summary["artifacts"].update({k: str(v) for k, v in paths.items()})
    index = {
        "run_id": state.run_id,
        "created_at": ended.isoformat(),
        "scan_reports": state.scan_report_paths,
        "loop_log_jsonl": str(log_path),
        "export_session_summary": export_session_summary,
        "final_summary": str(session_md) if export_session_summary else None,
        "metadata": str(session_meta) if export_session_summary else None,
        "note": "export_session_summary=false suppresses session_summary.md/csv/meta and their sessions/latest aliases only; operational watch/session trace artifacts are still written.",
        "rejected_csvs": [str(i.get("rejected_path")) for i in iterations if i.get("rejected_path")],
        "artifacts": {k: str(v) for k, v in paths.items()},
    }
    artifacts_index.write_text(json.dumps(index, indent=2, sort_keys=True, default=str), encoding="utf-8")
    meta_payload = {"summary": summary, "iterations": iterations, "artifacts_index": index}
    if export_session_summary:
        session_meta.write_text(json.dumps(meta_payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    meta_path.write_text(json.dumps(meta_payload, indent=2, sort_keys=True, default=str), encoding="utf-8")

    shutil.copyfile(csv_path, latest_csv)
    shutil.copyfile(md_path, latest_md)
    shutil.copyfile(meta_path, latest_meta)
    latest_aliases = [
        (iteration_csv, "iteration_summaries.csv"),
        (history_csv, "candidates_history.csv"),
        (rejected_csv, "rejected_summary.csv"),
        (rejected_examples_csv, "rejected_examples.csv"),
        (filter_sensitivity_csv, "filter_sensitivity.csv"),
        (ladder_anomalies_csv, "ladder_anomalies.csv"),
        (domain_breakdown_csv, "domain_breakdown.csv"),
        (alpha_family_summary_csv, "alpha_family_summary.csv"),
        (errors_jsonl, "errors.jsonl"),
        (artifacts_index, "artifacts_index.json"),
    ]
    if export_session_summary:
        latest_aliases = [(session_md, "session_summary.md"), (session_csv, "session_summary.csv"), (session_meta, "session_summary.meta.json"), *latest_aliases]
    else:
        for name in ("session_summary.md", "session_summary.csv", "session_summary.meta.json"):
            (latest_session_dir / name).unlink(missing_ok=True)
    for src, name in latest_aliases:
        if src.exists():
            shutil.copyfile(src, latest_session_dir / name)
    return summary, paths


def _write_watch_csv(path: Path, candidates: list[CandidateTracker]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=WATCH_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for c in candidates:
            writer.writerow(c.as_row())


def _write_summary_csv(path: Path, summary: dict[str, Any]) -> None:
    scalar = {k: v for k, v in summary.items() if not isinstance(v, (dict, list))}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(scalar.keys()))
        writer.writeheader()
        writer.writerow(scalar)


def _write_iteration_summaries(path: Path, run_id: str, iterations: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=ITERATION_SUMMARY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for it in iterations:
            metrics = it.get("metrics", {})
            changes = it.get("changes", {})
            writer.writerow({"run_id": run_id, "iteration": it.get("iteration"), "timestamp": it.get("timestamp"), "status": it.get("status"), **metrics, **changes})


def _write_candidate_history(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CANDIDATE_HISTORY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _write_rejected_summary(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=REJECTED_SUMMARY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _write_rejected_examples(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=REJECTED_EXAMPLE_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _render_watch_md(summary: dict[str, Any], candidates: list[CandidateTracker], iterations: list[dict[str, Any]]) -> str:
    persistent = sorted([c for c in candidates if c.times_seen > 1], key=lambda c: ((c.best_net_return or -999), c.times_seen), reverse=True)[:20]
    by_conf = sorted(candidates, key=lambda c: (c.best_confidence_score or -999), reverse=True)[:20]
    by_daily = sorted(candidates, key=lambda c: (_num(c.row.get("net_return_per_day")) or -999), reverse=True)[:20]
    hidden = {"best_candidate_overall", "artifacts", "top_rejection_reasons_over_session", "final_candidates", "filter_sensitivity_top", "ladder_anomalies_top", "domain_breakdown", "alpha_family_summary"}
    return "\n".join([
        "# Near-certain session summary (research-only)", "",
        "> Official candidates are only rows that passed the configured near-certain filters. Sensitivity rows, watch-only alpha families, and ladder anomalies are diagnostics for manual review only.",
        "",
        "## Final summary",
        *[f"- **{k}**: {v}" for k, v in summary.items() if k not in hidden],
        "", "## Best candidate overall", _md_table([summary.get("best_candidate_overall") or {}], ["status", "question", "outcome", "last_ask", "best_net_return", "best_confidence_score", "last_recommendation", "times_seen"]),
        "", "## Persistent candidates by best net", _md_table([c.as_row() for c in persistent], ["status", "question", "outcome", "last_ask", "best_net_return", "best_confidence_score", "last_recommendation", "times_seen"]),
        "", "## Candidates by confidence", _md_table([c.as_row() for c in by_conf], ["status", "question", "outcome", "last_ask", "best_net_return", "best_confidence_score", "last_recommendation", "times_seen"]),
        "", "## Candidates by net_return_per_day", _md_table([c.row for c in by_daily], ["question", "outcome", "best_ask", "net_return_if_correct", "net_return_per_day", "confidence_score", "recommendation"]),
        "", "## Alpha families",
        "_Diagnostic only; HIGH_PRICE rows still need the official candidate filter, watch-only families are not official candidates._",
        _md_table(summary.get("alpha_family_summary", []), ["alpha_family", "total_count", "official_candidates", "watch_only", "review_manually", "high_confidence", "rejected", "recommended_action"]),
        "", "## Filter sensitivity",
        "_Hypothetical relaxed/tightened scenarios only; they do not change the official decision._",
        _md_table(summary.get("filter_sensitivity_top", []), ["scenario_id", "min_price", "max_price", "min_net_return", "min_depth_top", "max_days_to_expiry", "hypothetical_candidate_count", "delta_vs_official_candidates", "avg_net_return_if_correct"]),
        "", "## Ladder anomalies",
        "_All ladder anomalies are REVIEW_MANUALLY diagnostics._",
        _md_table(summary.get("ladder_anomalies_top", []), ["alpha_family", "domain", "question", "best_ask", "comparison_question", "comparison_best_ask", "why_flagged"]),
        "", "## Domain breakdown",
        _md_table(summary.get("domain_breakdown", []), ["domain", "total_rows", "official_candidates", "rejected", "rejection_rate", "avg_best_ask", "top_rejection_reason", "alpha_families"]),
        "", "## Rejections", _md_table(summary.get("top_rejection_reasons_over_session", []), REJECTED_SUMMARY_COLUMNS),
        "", "## Iterations", _md_table(iterations, ["iteration", "timestamp", "status"]),
        "", "## Safety", "- Public/read-only Polymarket Gamma + CLOB only.", "- No trading/orders/wallet/private keys/auth/signing/broker/paper execution/Telegram/external alerts.",
    ])



def _final_candidate_rows(candidates: list[CandidateTracker], persistent_threshold: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for c in candidates:
        row = c.as_row()
        row["persistent"] = c.times_seen >= persistent_threshold
        row["best_ask"] = c.last_ask
        row["net_return_if_correct"] = c.best_net_return
        row["net_return_per_day"] = c.row.get("net_return_per_day")
        row["confidence_score"] = c.best_confidence_score
        row["recommendation"] = c.best_recommendation or c.last_recommendation
        row["resolution_risk_score"] = c.row.get("resolution_risk_score")
        row["risk_flags"] = c.row.get("risk_flags")
        row["hours_to_expiry"] = c.row.get("hours_to_expiry")
        rows.append(row)
    return sorted(
        rows,
        key=lambda r: (
            bool(r.get("persistent")),
            float(r.get("best_net_return") or -999),
            float(r.get("best_confidence_score") or -999),
            int(r.get("times_seen") or 0),
        ),
        reverse=True,
    )[:20]

def _print_session_header(state: NearCertainWatchState, args: Any) -> None:
    if bool(getattr(args, "compact", False)):
        return
    planned = _fmt_seconds(state.planned_duration_seconds) if state.planned_duration_seconds is not None else ("forever" if getattr(args, "run_forever", False) else "by iterations")
    print("# Near-certain watch session dashboard")
    print(f"run_id={state.run_id} session={state.session_name} mode=READ-ONLY start={state.started_at}")
    print(f"planned_duration={planned} iterations_planned={state.iterations_planned} interval={state.interval_seconds}s")
    full_scan = bool(getattr(args, "full_scan", False))
    print(f"limits: markets={getattr(args, 'market_limit', '')} orderbooks={getattr(args, 'orderbook_limit', '')} top_n={getattr(args, 'print_top_n', '')} full_scan={full_scan} page_size={getattr(args, 'page_size', '')} max_pages={getattr(args, 'max_pages', '')}")
    print(f"filters: price=[{getattr(args, 'min_price', '')},{getattr(args, 'max_price', '')}] min_volume={getattr(args, 'min_volume', '')} max_days={getattr(args, 'max_days_to_expiry', '')} min_net={getattr(args, 'min_net_return', '')}")
    print("Safety: public/read-only only; no auth, wallet, orders, signing, broker, paper, Telegram, or external alerts.")


def _print_iteration(state: NearCertainWatchState, iteration: dict[str, Any], scan: dict[str, Any], changes: dict[str, list[CandidateTracker]], args: Any) -> None:
    metrics = iteration.get("metrics", {})
    rows = scan.get("rows", [])
    elapsed = (datetime.now(timezone.utc) - (_parse_dt(state.started_at) or datetime.now(timezone.utc))).total_seconds()
    if bool(getattr(args, "compact", False)):
        best_net = max([float(r.get("net_return_if_correct") or 0) for r in rows], default=0.0)
        print(f"[{datetime.now().strftime('%H:%M:%S')}] iter={iteration['iteration']} runtime={elapsed:.0f}s candidates={metrics.get('candidates', 0)} new={len(changes['new'])} improved={len(changes['improved'])} worsened={len(changes['worsened'])} best_net={best_net:.2%} errors={state.total_errors + int(metrics.get('errors') or 0)} next={_delay(args):.0f}s")
        return
    only_new = bool(getattr(args, "only_new", False))
    interesting = changes["new"] + changes["improved"] + [c for c in changes["changed"] if c.recommendation_change]
    if only_new and not interesting:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] iter={iteration['iteration']} no new/upgraded candidates; candidates={metrics.get('candidates', 0)}")
        return
    rec = Counter(str(r.get("recommendation") or "") for r in rows)
    best_net = max([float(r.get("net_return_if_correct") or 0) for r in rows], default=0.0)
    best_score = max([float(r.get("confidence_score") or 0) for r in rows], default=0.0)
    next_scan = datetime.now(timezone.utc) + timedelta(seconds=_delay(args))
    print("\n# Iteration dashboard")
    print(f"run={state.run_id} iter={iteration['iteration']}/{state.iterations_planned or '∞'} ts={iteration['timestamp']} runtime={_fmt_seconds(elapsed)} next_scan={next_scan.isoformat()}")
    print(f"scan: markets={metrics.get('markets_downloaded', 0)}/{metrics.get('markets_requested', '')} pages={metrics.get('pages_fetched', 0)} cursor_status={metrics.get('next_cursor_end_status', '')} partial={metrics.get('partial_scan', False)} prebook={metrics.get('prebook_markets', 0)} books={metrics.get('orderbook_tokens_checked', 0)} ok_books={metrics.get('books_success', 0)} failed_books={metrics.get('books_failed', 0)}")
    print(f"candidates={metrics.get('candidates', 0)} new={len(changes['new'])} active={len(changes['active'])} disappeared={len(changes['disappeared'])} improved={len(changes['improved'])} worsened={len(changes['worsened'])}")
    print(f"best: high={rec.get('HIGH_CONFIDENCE_RESEARCH', 0)} watch={rec.get('WATCH', 0)} review={rec.get('REVIEW_MANUALLY', 0)} best_net={best_net:.2%} best_score={best_score:.2f} scan_runtime={metrics.get('runtime_seconds', 0)}s")
    if bool(getattr(args, "show_health", True)):
        warnings = metrics.get("health_warnings") or []
        print(f"health: gamma={metrics.get('gamma_status')} clob={metrics.get('clob_status')} warnings={'; '.join(warnings) if warnings else 'none'}")
    print("\nCandidates:")
    _print_candidate_table(_top_rows(rows, int(getattr(args, "print_top_n", 10) or 10)))
    if bool(getattr(args, "show_deltas", True)):
        print("\nDeltas:")
        delta_rows = changes["new"] + changes["improved"] + changes["worsened"] + [c for c in changes["changed"] if c.recommendation_change]
        _print_delta_table(delta_rows[: int(getattr(args, "print_top_n", 10) or 10)])
    if bool(getattr(args, "show_rejections", False)) and scan.get("rejected_rows") is not None:
        print("\nRejections:")
        rej = _rejection_counter(scan.get("rejected_rows", []))
        prev = state.rejected_counts_by_iteration[-2] if len(state.rejected_counts_by_iteration) > 1 else Counter()
        if not rej:
            print("_None_")
        else:
            for reason, count in rej.most_common(10):
                print(f"- {reason}: {count} ({count - prev.get(reason, 0):+d} vs prev)")
    if bool(getattr(args, "show_alpha_families", False)):
        print("\nAlpha families:")
        fam = _alpha_family_counter(scan.get("rows", []), scan.get("rejected_rows", []))
        if not fam:
            print("_None_")
        else:
            for family, count in fam.most_common(10):
                print(f"- {family}: {count}")


def _print_final(summary: dict[str, Any], paths: dict[str, Path], *, show_final_table: bool = True, show_alpha_families: bool = False, show_sensitivity_summary: bool = False) -> None:
    print("\n# Near-certain watch final summary")
    for key in ["run_id", "session_name", "planned_duration_seconds", "actual_duration_seconds", "iterations_planned", "iterations_completed", "successful_iterations", "failed_iterations", "total_unique_candidates_seen", "persistent_candidates", "one_shot_candidates", "high_confidence_seen", "watch_seen", "review_seen", "best_net_return_seen", "best_confidence_seen", "candidates_seen_multiple_times"]:
        print(f"{key}: {summary.get(key)}")
    if show_final_table:
        print("Final candidates:")
        _print_candidate_table(summary.get("final_candidates", []))
    if show_alpha_families:
        print("Alpha families:")
        _print_simple_table(summary.get("alpha_family_summary", []), ["alpha_family", "total_count", "official_candidates", "watch_only", "review_manually", "recommended_action"])
    if show_sensitivity_summary:
        print("Filter sensitivity (hypothetical; official decision unchanged):")
        _print_simple_table(summary.get("filter_sensitivity_top", []), ["scenario_id", "min_price", "max_price", "min_net_return", "min_depth_top", "max_days_to_expiry", "hypothetical_candidate_count", "delta_vs_official_candidates"])
    print("Artifacts:")
    for k, v in paths.items():
        print(f"- {k}: {v}")
    print("Safety: read-only local scanner; no trading/orders/wallet/auth/signing/broker/paper/Telegram/alerts.")

def _top_rows(rows: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: (float(r.get("net_return_if_correct") or 0), float(r.get("confidence_score") or 0)), reverse=True)[:n]


def _top_summary(rows: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    return [{"market_id": r.get("market_id"), "token_id": r.get("token_id"), "outcome": r.get("outcome"), "best_ask": r.get("best_ask"), "net_return_if_correct": r.get("net_return_if_correct"), "confidence_score": r.get("confidence_score"), "recommendation": r.get("recommendation")} for r in _top_rows(rows, n)]


def _print_rows(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("_None_")
        return
    for r in rows:
        print(f"- {str(r.get('question') or r.get('market_id') or '')[:90]} | {r.get('outcome','')} ask={_fmt(r.get('best_ask') or r.get('last_ask'))} net={_pct(r.get('net_return_if_correct') or r.get('last_net_return'))} score={_fmt(r.get('confidence_score') or r.get('last_confidence_score'))} rec={r.get('recommendation') or r.get('last_recommendation') or ''} status={r.get('status','')}")


def _md_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_None_"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(c, "")).replace("|", "\\|")[:140] for c in columns) + " |")
    return "\n".join(lines)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")


def _changes_summary(changes: dict[str, list[CandidateTracker]]) -> dict[str, int]:
    return {k: len(v) for k, v in changes.items()}


def _delay(args: Any) -> float:
    base = float(getattr(args, "interval_seconds", 0) or 0)
    jitter = float(getattr(args, "sleep_jitter_seconds", 0) or 0)
    return max(0.0, base + (random.uniform(0, jitter) if jitter > 0 else 0.0))


def _duration_seconds(args: Any) -> float | None:
    seconds = getattr(args, "duration_seconds", None)
    minutes = getattr(args, "duration_minutes", None)
    total = 0.0
    if minutes not in (None, ""):
        total += float(minutes) * 60.0
    if seconds not in (None, ""):
        total += float(seconds)
    return total if total > 0 else None


def _target_iterations(args: Any, duration_seconds: float | None) -> int | None:
    if bool(getattr(args, "run_forever", False)):
        return None
    interval = max(0.000001, float(getattr(args, "interval_seconds", 0) or 0))
    iterations = int(getattr(args, "iterations", 1) or 1)
    duration_wins = duration_seconds is not None and not bool(getattr(args, "iterations_explicit_priority", False))
    if duration_wins:
        return max(1, int((duration_seconds + interval - 0.000001) // interval))
    return max(0, iterations)


def _should_refresh(args: Any) -> bool:
    refresh = bool(getattr(args, "refresh_terminal", getattr(args, "clear_screen", False)))
    return refresh and not bool(getattr(args, "compact", False)) and sys.stdout.isatty()


def _sleep_with_status(delay: float, args: Any, sleeper: Callable[[float], None]) -> None:
    every = float(getattr(args, "status_every_seconds", 0) or 0)
    if every <= 0 or bool(getattr(args, "compact", False)):
        sleeper(delay)
        return
    remaining = delay
    while remaining > 0:
        chunk = min(every, remaining)
        sleeper(chunk)
        remaining -= chunk
        if remaining > 0:
            print(f"sleep_progress remaining={remaining:.0f}s")


def _record_candidate_history(state: NearCertainWatchState, iteration: int, timestamp: datetime, changes: dict[str, list[CandidateTracker]]) -> None:
    for tracker in changes["changed"]:
        row = tracker.row or {}
        state.candidates_history.append({
            "run_id": state.run_id,
            "iteration": iteration,
            "timestamp": timestamp.isoformat(),
            "market_id": tracker.market_id,
            "token_id": tracker.token_id,
            "question": tracker.question or row.get("question", ""),
            "outcome": tracker.outcome,
            "status": tracker.status,
            "recommendation": tracker.last_recommendation or row.get("recommendation", ""),
            "best_ask": row.get("best_ask"),
            "best_bid": row.get("best_bid"),
            "spread": row.get("spread"),
            "depth_top": row.get("depth_top"),
            "net_return_if_correct": row.get("net_return_if_correct"),
            "net_return_per_day": row.get("net_return_per_day"),
            "confidence_score": row.get("confidence_score"),
            "resolution_risk_score": row.get("resolution_risk_score"),
            "risk_flags": row.get("risk_flags"),
            "alpha_family": row.get("alpha_family"),
            "hours_to_expiry": row.get("hours_to_expiry"),
            "first_seen": tracker.first_seen,
            "times_seen": tracker.times_seen,
            "ask_change": tracker.price_change,
            "net_return_change": tracker.net_return_change,
            "score_change": tracker.score_change,
        })


def _record_observed_rows(state: NearCertainWatchState, iteration: int, timestamp: datetime, rows: list[dict[str, Any]], rejected_rows: list[dict[str, Any]]) -> None:
    for row in [*rows, *rejected_rows]:
        observed = dict(row)
        observed["run_id"] = state.run_id
        observed["iteration"] = iteration
        observed["timestamp"] = timestamp.isoformat()
        if observed.get("filter_reason") in (None, "") and not observed.get("rejection_reason"):
            observed["filter_reason"] = "PASS"
        state.observed_rows.append(observed)


def _record_rejected_examples(state: NearCertainWatchState, iteration: int, timestamp: datetime, rows: list[dict[str, Any]], per_reason: int) -> None:
    per_reason = max(0, int(per_reason))
    if per_reason == 0:
        return
    for row in rows:
        reason = str(row.get("rejection_reason") or row.get("filter_reason") or "UNKNOWN")
        if state.rejected_example_counts[reason] >= per_reason:
            continue
        example = {col: row.get(col, "") for col in REJECTED_EXAMPLE_COLUMNS}
        example.update({
            "run_id": state.run_id,
            "iteration": iteration,
            "timestamp": timestamp.isoformat(),
            "rejection_reason": reason,
            "confidence_score_if_computed": row.get("confidence_score", ""),
            "why_rejected_detail": row.get("why_rejected_detail") or reason,
        })
        state.rejected_examples.append(example)
        state.rejected_example_counts[reason] += 1


def _mark_high_volume_stale_price(changes: dict[str, list[CandidateTracker]]) -> None:
    for tracker in changes.get("changed", []):
        row = tracker.row or {}
        if tracker.times_seen < 2:
            continue
        ask_change = abs(tracker.price_change or 0.0)
        volume = _num(row.get("volume") or row.get("total_volume")) or 0.0
        volume_24h = _num(row.get("volume_24h")) or 0.0
        if ask_change <= 0.001 and max(volume, volume_24h) >= 50_000 and _num(row.get("best_ask")) is not None:
            row["alpha_family"] = "HIGH_VOLUME_STALE_PRICE"
            row["alpha_family_recommended_action"] = "WATCH_ONLY"
            tracker.row = row


def _rejection_counter(rows: list[dict[str, Any]]) -> Counter:
    return Counter(str(r.get("rejection_reason") or r.get("filter_reason") or r.get("reason") or "UNKNOWN") for r in rows)


def _alpha_family_counter(rows: list[dict[str, Any]], rejected_rows: list[dict[str, Any]]) -> Counter:
    return Counter(str(r.get("alpha_family") or "UNKNOWN") for r in [*rows, *rejected_rows])


def _rejected_summary_rows(counters: list[Counter]) -> list[dict[str, Any]]:
    totals: Counter = Counter()
    first: dict[str, int] = {}
    last: dict[str, int] = {}
    maxes: Counter = Counter()
    for idx, counter in enumerate(counters, start=1):
        for reason, count in counter.items():
            totals[reason] += count
            first.setdefault(reason, idx)
            last[reason] = idx
            maxes[reason] = max(maxes.get(reason, 0), count)
    iterations = max(1, len(counters))
    return [
        {"reason": reason, "total_count": total, "avg_count_per_iteration": round(total / iterations, 3), "max_count_in_iteration": maxes.get(reason, 0), "first_seen_iteration": first.get(reason), "last_seen_iteration": last.get(reason)}
        for reason, total in totals.most_common()
    ]


def _health_warnings(scan: dict[str, Any], runtime: float, args: Any, health: dict[str, Any], iterations: list[dict[str, Any]], changes: dict[str, list[CandidateTracker]]) -> list[str]:
    warnings: list[str] = []
    metrics = scan.get("metrics", {})
    if int(health.get("books_failed") or 0) > 0:
        warnings.append("books_failed")
    if int(metrics.get("errors") or 0) > 0 or health.get("http_or_rate_errors"):
        warnings.append("api_errors")
    if bool(metrics.get("partial_scan")):
        warnings.append("partial_scan")
    if bool(getattr(args, "warn_if_runtime_exceeds_interval", True)) and runtime > float(getattr(args, "interval_seconds", 0) or 0) > 0:
        warnings.append("runtime_exceeds_interval")
    prev_candidates = int(iterations[-1].get("metrics", {}).get("candidates") or 0) if iterations else 0
    current_candidates = int(metrics.get("candidates") or 0)
    if iterations and prev_candidates and current_candidates >= prev_candidates * 3:
        warnings.append("candidate_jump")
    recent = [int(i.get("metrics", {}).get("candidates") or 0) for i in iterations[-2:]] + [current_candidates]
    if len(recent) >= 3 and all(v == 0 for v in recent):
        warnings.append("no_candidates_many_iterations")
    return warnings


def _near_certain_cfg_from_args(config: EffectiveConfig, args: Any | None):
    return load_near_certain_config(
        config,
        overrides={
            "min_price": getattr(args, "min_price", None) if args is not None else None,
            "max_price": getattr(args, "max_price", None) if args is not None else None,
            "min_total_volume": getattr(args, "min_volume", None) if args is not None else None,
            "max_days_to_expiry": getattr(args, "max_days_to_expiry", None) if args is not None else None,
            "min_net_return": getattr(args, "min_net_return", None) if args is not None else None,
        },
    )


def _persistent_seen_fraction(config: EffectiveConfig) -> float:
    # Avoid adding a typed config field for a watch-only value; config/config.yaml documents the default.
    return 0.5


def _fmt_seconds(value: float | None) -> str:
    if value is None:
        return ""
    value = float(value)
    if value >= 3600:
        return f"{value / 3600:.2f}h"
    if value >= 60:
        return f"{value / 60:.1f}m"
    return f"{value:.0f}s"


def _print_candidate_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("_None_")
        return
    print("status | recommendation | question | outcome | ask | net% | net/day% | exp | conf | risk | flags")
    for r in rows:
        print(" | ".join([
            str(r.get("status") or ""), str(r.get("recommendation") or ""), str(r.get("question") or "")[:52], str(r.get("outcome") or ""),
            _fmt(r.get("best_ask")), _pct(r.get("net_return_if_correct")), _pct(r.get("net_return_per_day")), _expiry(r.get("hours_to_expiry")),
            _fmt(r.get("confidence_score")), _fmt(r.get("resolution_risk_score")), str(r.get("risk_flags") or "")[:30],
        ]))


def _print_simple_table(rows: list[dict[str, Any]], columns: list[str]) -> None:
    if not rows:
        print("_None_")
        return
    print(" | ".join(columns))
    for row in rows[:10]:
        print(" | ".join(str(row.get(col, ""))[:80] for col in columns))


def _print_delta_table(trackers: list[CandidateTracker]) -> None:
    if not trackers:
        print("_None_")
        return
    print("question | outcome | status | ask Δ | net Δ | score Δ | rec changed")
    for c in trackers:
        print(f"{(c.question or c.market_id)[:52]} | {c.outcome} | {c.status} | {_fmt(c.price_change)} | {_pct(c.net_return_change)} | {_fmt(c.score_change)} | {c.recommendation_change}")


def _expiry(hours: Any) -> str:
    h = _num(hours)
    if h is None:
        return ""
    return f"{h / 24:.1f}d" if h >= 24 else f"{h:.1f}h"

def _num(v: Any) -> float | None:
    try:
        if v in (None, ""):
            return None
        return float(v)
    except Exception:
        return None


def _diff(new: float | None, old: float | None) -> float | None:
    if new is None or old is None:
        return None
    return new - old


def _max_num(a: float | None, b: float | None) -> float | None:
    vals = [v for v in (a, b) if v is not None]
    return max(vals) if vals else None


def _parse_dt(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _fmt(v: Any) -> str:
    n = _num(v)
    return "" if n is None else f"{n:.4g}"


def _pct(v: Any) -> str:
    n = _num(v)
    return "" if n is None else f"{n:.2%}"
