"""Persistence/reporting for public read-only Polymarket market WebSocket streams."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import profile_reports_dir

EVENT_COLUMNS = ["received_at", "event_type", "token_id", "market_id", "side", "price", "size", "best_bid", "best_ask", "bid_size", "ask_size", "mid", "spread", "depth_top", "tick_size", "trade_price", "trade_size", "trade_side", "level_removed", "removal_reason", "parse_status", "raw_json"]
STATE_COLUMNS = ["token_id", "market_id", "best_bid", "best_ask", "bid_size", "ask_size", "mid", "spread", "depth_top", "tick_size", "last_trade_price", "last_trade_size", "last_event_type", "first_seen_at", "last_updated_at", "update_count", "snapshot_count", "price_change_count", "best_bid_ask_count", "trade_count", "unknown_count", "removed_level_count", "initial_best_bid", "initial_best_ask", "initial_depth_top", "initial_rest_best_bid", "initial_rest_best_ask", "initial_rest_depth_top", "initial_snapshot_status", "drift_best_bid", "drift_best_ask", "status", "error", "selection_reason", "question", "outcome", "eligible_for_paper", "stored_buy_net_edge", "stored_implied_prob_devigged"]
RECONCILIATION_COLUMNS = ["checked_at", "token_id", "market_id", "rest_best_bid", "rest_best_ask", "rest_depth_top", "rest_status", "ws_best_bid", "ws_best_ask", "ws_depth_top", "best_bid_diff", "best_ask_diff", "depth_diff", "state_matches_rest", "reconciliation_status", "error"]
LIFECYCLE_COLUMNS = ["token_id", "market_id", "question", "outcome", "external_fair_prob", "current_bid", "current_ask", "current_mid", "current_spread", "current_depth", "current_buy_net_edge", "is_still_candidate_ws", "reason_if_not_ws", "initial_edge", "final_edge", "min_edge", "max_edge", "edge_change", "lifetime_seconds", "first_seen_at", "last_seen_at", "lost_count", "recovered_count"]


def save_websocket_stream_outputs(
    *,
    raw_messages: list[dict[str, Any]],
    events: list[dict[str, Any]],
    states: list[dict[str, Any]],
    selected_tokens: list[dict[str, Any]],
    config: EffectiveConfig,
    data_dir: str | Path,
    command: str,
    parameters: dict[str, Any],
    errors: list[str] | None = None,
    reconnects: int = 0,
    selection_rows: list[dict[str, Any]] | None = None,
    reconciliation_rows: list[dict[str, Any]] | None = None,
    lifecycle_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw_dir = data_dir / "raw" / "websocket"
    processed_dir = data_dir / "processed" / "websocket"
    reports_dir = profile_reports_dir(data_dir, "football_only")
    raw_dir.mkdir(parents=True, exist_ok=True)
    processed_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    raw_jsonl = raw_dir / f"polymarket_market_ws_{stamp}.jsonl"
    events_csv = processed_dir / f"polymarket_orderbook_events_{stamp}.csv"
    state_csv = processed_dir / f"polymarket_book_state_{stamp}.csv"
    reconciliation_csv = processed_dir / f"polymarket_ws_reconciliation_{stamp}.csv"
    lifecycle_csv = processed_dir / f"polymarket_ws_candidate_lifecycle_{stamp}.csv"
    selection_csv = processed_dir / f"polymarket_ws_token_selection_{stamp}.csv"
    report_csv = reports_dir / f"polymarket_ws_stream_{stamp}.csv"
    report_md = reports_dir / f"polymarket_ws_stream_{stamp}.md"
    report_meta = reports_dir / f"polymarket_ws_stream_{stamp}.meta.json"

    selection_rows = selection_rows or []
    reconciliation_rows = reconciliation_rows or []
    lifecycle_rows = lifecycle_rows or []
    _write_jsonl(raw_jsonl, raw_messages)
    _write_csv(events_csv, events, EVENT_COLUMNS)
    _write_csv(state_csv, states, STATE_COLUMNS)
    _write_csv(reconciliation_csv, reconciliation_rows, RECONCILIATION_COLUMNS)
    _write_csv(lifecycle_csv, lifecycle_rows, LIFECYCLE_COLUMNS)
    _write_csv(selection_csv, selection_rows, ["token_id", "market_id", "question", "outcome", "selection_status", "selection_reason", "best_bid", "best_ask", "mid", "spread", "depth_top", "executable_score", "market_type"])
    report_rows = per_token_summary_rows(states, events, selected_tokens, reconciliation_rows)
    _write_csv(report_csv, report_rows, list(dict.fromkeys([*STATE_COLUMNS, "event_count", "parsed_event_count", "unknown_event_count", "reconciliation_status"])))
    metrics = websocket_metrics(raw_messages, events, states, selected_tokens, selection_rows=selection_rows, reconciliation_rows=reconciliation_rows, lifecycle_rows=lifecycle_rows, errors=errors or [], reconnects=reconnects)
    report_md.write_text(render_websocket_markdown(metrics, report_rows, lifecycle_rows, config), encoding="utf-8")

    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["GET /book public read-only CLOB", "public CLOB market websocket"],
        "command": command,
        "parameters": parameters,
        "universe_profile": "football_only",
        "filters_applied": {"token_selection_mode": parameters.get("selection_mode"), "max_tokens": parameters.get("max_tokens")},
        "errors": errors or [],
        "safety_flags": safety_flags(config),
    }
    sidecars = {
        "raw_jsonl_meta": write_artifact_metadata(raw_jsonl, row_count=len(raw_messages), run_meta=run_meta),
        "events_csv_meta": write_artifact_metadata(events_csv, row_count=len(events), run_meta=run_meta),
        "state_csv_meta": write_artifact_metadata(state_csv, row_count=len(states), run_meta=run_meta),
        "reconciliation_csv_meta": write_artifact_metadata(reconciliation_csv, row_count=len(reconciliation_rows), run_meta=run_meta),
        "lifecycle_csv_meta": write_artifact_metadata(lifecycle_csv, row_count=len(lifecycle_rows), run_meta=run_meta),
        "selection_csv_meta": write_artifact_metadata(selection_csv, row_count=len(selection_rows), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(report_rows), run_meta=run_meta),
        "report_md_meta": write_artifact_metadata(report_md, row_count=len(report_rows), run_meta=run_meta),
    }
    meta_payload = {"generated_at": run_meta["generated_at"], "config_hash": config.config_hash, "metrics": metrics, "paths": {"raw_jsonl": str(raw_jsonl), "processed_events_csv": str(events_csv), "processed_state_csv": str(state_csv), "reconciliation_csv": str(reconciliation_csv), "lifecycle_csv": str(lifecycle_csv), "selection_csv": str(selection_csv), "report_csv": str(report_csv), "report_markdown": str(report_md)}, "parameters": parameters, "safety_flags": safety_flags(config), "source_endpoints": run_meta["source_endpoints"], "errors": errors or []}
    report_meta.write_text(json.dumps(meta_payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    return {"raw_jsonl": raw_jsonl, "processed_events_csv": events_csv, "processed_state_csv": state_csv, "reconciliation_csv": reconciliation_csv, "lifecycle_csv": lifecycle_csv, "selection_csv": selection_csv, "report_csv": report_csv, "report_markdown": report_md, "report_meta_json": report_meta, **sidecars}


def websocket_metrics(raw_messages: list[dict[str, Any]], events: list[dict[str, Any]], states: list[dict[str, Any]], selected_tokens: list[dict[str, Any]], *, selection_rows: list[dict[str, Any]], reconciliation_rows: list[dict[str, Any]], lifecycle_rows: list[dict[str, Any]], errors: list[str], reconnects: int) -> dict[str, Any]:
    selected_count = sum(1 for row in selection_rows if row.get("selection_status") == "SELECTED") or len(selected_tokens)
    rejected_rows = [row for row in selection_rows if row.get("selection_status") != "SELECTED"]
    return {
        "tokens_considered": len(selection_rows) or len(selected_tokens),
        "tokens_selected": selected_count,
        "tokens_rejected": len(rejected_rows),
        "rejected_by_reason": dict(Counter(str(row.get("selection_reason") or "") for row in rejected_rows)),
        "messages_received": len(raw_messages),
        "messages_processed": len(raw_messages),
        "processed_events": len(events),
        "book_states": len(states),
        "event_type_counts": dict(Counter(str(row.get("event_type") or "") for row in events)),
        "parse_status_counts": dict(Counter(str(row.get("parse_status") or "") for row in events)),
        "state_status_counts": dict(Counter(str(row.get("status") or "") for row in states)),
        "tokens_with_bid_ask": sum(1 for row in states if row.get("best_bid") not in (None, "") and row.get("best_ask") not in (None, "")),
        "reconciliation_count": len(reconciliation_rows),
        "reconciliation_status_counts": dict(Counter(str(row.get("reconciliation_status") or "") for row in reconciliation_rows)),
        "reconciliation_mismatches": sum(1 for row in reconciliation_rows if row.get("reconciliation_status") not in {"", "MATCH"}),
        "lifecycle_rows": len(lifecycle_rows),
        "lifecycle_reason_counts": dict(Counter(str(row.get("reason_if_not_ws") or "") for row in lifecycle_rows)),
        "reconnects": int(reconnects),
        "errors": len(errors),
        "error_messages": errors[:20],
    }


def per_token_summary_rows(states: list[dict[str, Any]], events: list[dict[str, Any]], selected_tokens: list[dict[str, Any]], reconciliation_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events_by_token = Counter(str(row.get("token_id") or "") for row in events if row.get("token_id"))
    parsed_by_token = Counter(str(row.get("token_id") or "") for row in events if row.get("token_id") and row.get("parse_status") == "parsed")
    unknown_by_token = Counter(str(row.get("token_id") or "") for row in events if row.get("token_id") and row.get("parse_status") == "unknown_message_type")
    selected_by_token = {str(row.get("token_id") or ""): row for row in selected_tokens}
    latest_recon = {str(row.get("token_id") or ""): row for row in reconciliation_rows if row.get("token_id")}
    rows = []
    for state in states:
        token = str(state.get("token_id") or "")
        selected = selected_by_token.get(token, {})
        row = dict(state)
        row.setdefault("selection_reason", selected.get("selection_reason", ""))
        row.setdefault("question", selected.get("question", ""))
        row.setdefault("outcome", selected.get("outcome", ""))
        row["event_count"] = events_by_token[token]
        row["parsed_event_count"] = parsed_by_token[token]
        row["unknown_event_count"] = unknown_by_token[token]
        row["reconciliation_status"] = latest_recon.get(token, {}).get("reconciliation_status", "")
        rows.append(row)
    return rows


def render_websocket_markdown(metrics: dict[str, Any], rows: list[dict[str, Any]], lifecycle_rows: list[dict[str, Any]], config: EffectiveConfig) -> str:
    return "\n".join([
        "# Polymarket market WebSocket stream",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "## Summary",
        *[f"- {key}: {value}" for key, value in metrics.items()],
        "",
        "## Per-token summary",
        _markdown_table(rows, ["token_id", "question", "outcome", "best_bid", "best_ask", "spread", "depth_top", "update_count", "event_count", "status", "reconciliation_status", "selection_reason"]),
        "",
        "## Candidate lifecycle",
        _markdown_table(lifecycle_rows, ["token_id", "question", "outcome", "external_fair_prob", "current_ask", "current_buy_net_edge", "is_still_candidate_ws", "reason_if_not_ws"]),
        "",
        "## Safety",
        *[f"- {key}: {value}" for key, value in safety_flags(config).items()],
        "",
        "Safety: public market-data WebSocket/REST only; no user channel, no signing, no auth, no orders, no wallet, no paper execution.",
        "",
    ])


def safety_flags(config: EffectiveConfig) -> dict[str, Any]:
    return {"paper_mode": bool(config.paper_mode), "live_trading_enabled": bool(config.live_trading_enabled), "read_only_websocket_market_channel": True, "read_only_rest_orderbook_snapshot": True, "user_channel_enabled": False, "auth_required": False, "signing_enabled": False, "orders_enabled": False, "wallet_required": False, "broker_used": False, "paper_execution_used": False}


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    columns = list(dict.fromkeys([*columns, *(key for row in rows for key in row.keys())]))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in columns})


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


__all__ = ["save_websocket_stream_outputs", "safety_flags", "websocket_metrics", "per_token_summary_rows", "render_websocket_markdown"]
