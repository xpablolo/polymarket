"""Coverage reports for read-only football odds provider CSVs."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import artifact_metadata_path, write_artifact_metadata
from pm_sports.data.market_universe import load_latest_market_universe, profile_reports_dir
from pm_sports.data.orderbook_store import load_latest_orderbook_snapshots
from pm_sports.math.odds_math import external_odds_group_key
from pm_sports.research.football_matching import filter_pm_markets_for_provider_matching
from pm_sports.research.football_odds_validation import validate_football_odds_csv


def generate_football_odds_coverage(
    odds_csv: str | Path,
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    command: str = "football-odds-coverage",
) -> dict[str, Any]:
    data_dir = Path(data_dir)
    odds_path = Path(odds_csv)
    odds_rows = _load_csv(odds_path)
    validated_rows, validation_summary, _ = validate_football_odds_csv(odds_path, config, data_dir, save_artifacts=False)
    markets = load_latest_market_universe(data_dir, universe_profile="football_only")
    orderbooks = load_latest_orderbook_snapshots(data_dir, universe_profile="football_only")
    latest_fv_path = data_dir / "processed" / "external_fair_value" / "external_fair_value_football_latest.csv"
    fair_value_rows = _load_csv(latest_fv_path) if latest_fv_path.exists() else []
    provider_meta = _load_json_if_exists(artifact_metadata_path(odds_path))

    event_rows = event_coverage_rows(odds_rows, fair_value_rows)
    metrics = coverage_metrics(odds_rows, validated_rows, validation_summary, markets, orderbooks, fair_value_rows, provider_meta, config)
    paths = save_coverage_report(event_rows, metrics, config, data_dir, odds_path=odds_path, command=command)
    return {"rows": event_rows, "metrics": metrics, "paths": paths}


def coverage_metrics(
    odds_rows: list[dict[str, Any]],
    validated_rows: list[dict[str, Any]],
    validation_summary: dict[str, Any],
    markets: list[dict[str, Any]],
    orderbooks: list[dict[str, Any]],
    fair_value_rows: list[dict[str, Any]],
    provider_meta: dict[str, Any],
    config: EffectiveConfig | None = None,
) -> dict[str, Any]:
    provider_events = {str(row.get("event_name") or "") for row in odds_rows if row.get("event_name")}
    groups = {external_odds_group_key(row) for row in validated_rows}
    groups_by_bookmaker = Counter(str(row.get("group_bookmaker") or row.get("bookmaker") or "") for row in validated_rows)
    valid_groups_by_bookmaker: Counter[str] = Counter()
    for key in {external_odds_group_key(row) for row in validated_rows if row.get("validation_valid")}:
        group_rows = [row for row in validated_rows if external_odds_group_key(row) == key]
        if group_rows:
            valid_groups_by_bookmaker[str(group_rows[0].get("group_bookmaker") or group_rows[0].get("bookmaker") or "")] += 1
    overrounds = [_float(row.get("overround")) for row in validated_rows if _float(row.get("overround")) is not None]
    timestamps = sorted(str(row.get("timestamp") or "") for row in odds_rows if row.get("timestamp"))
    starts = sorted(str(row.get("start_time") or "") for row in odds_rows if row.get("start_time"))
    valid_books = [row for row in orderbooks if _truthy(row.get("has_bid")) and _truthy(row.get("has_ask")) and not row.get("error")]
    spreads = [_float(row.get("spread")) for row in orderbooks if _float(row.get("spread")) is not None]
    depths = [_float(row.get("depth_top")) for row in orderbooks if _float(row.get("depth_top")) is not None]
    candidate_rows = [row for row in fair_value_rows if _truthy(row.get("candidate")) or _truthy(row.get("candidate_buy")) or _truthy(row.get("candidate_sell"))]
    filter_result = filter_pm_markets_for_provider_matching(markets, orderbooks, config, diagnostics_only=False) if config is not None else {"summary": {}, "supported_markets": markets}
    high_confidence = [row for row in fair_value_rows if row.get("match_decision") == "MATCH_HIGH_CONFIDENCE" or row.get("match_confidence") == "high"]
    matched_provider_events = {str(row.get("external_event_name") or "") for row in fair_value_rows if row.get("external_event_name")}
    provider_event_names_norm = {str(row.get("normalized_event_name") or "").lower() for row in validated_rows}
    unmatched_pm_markets = [
        str(market.get("question") or market.get("market_id") or "")
        for market in markets
        if str(market.get("sport") or "") == "football" and not any(part and part in str(market.get("question") or "").lower() for part in provider_event_names_norm)
    ]
    parameters = provider_meta.get("parameters") or {}
    warning_counts = validation_summary.get("warning_counts") or {}
    return {
        "provider_rows_raw": int((provider_meta.get("metrics") or {}).get("raw_provider_rows") or parameters.get("raw_provider_rows") or len(odds_rows)),
        "provider_rows_after_filter_selection": len(odds_rows),
        "provider_rows": len(odds_rows),
        "provider_events": len(provider_events),
        "market_groups": len(groups),
        "provider_groups": len(groups),
        "groups_by_bookmaker": dict(groups_by_bookmaker),
        "valid_groups_by_bookmaker": dict(valid_groups_by_bookmaker),
        "provider_bookmakers": sorted({str(row.get("bookmaker") or "") for row in odds_rows if row.get("bookmaker")}),
        "selected_bookmakers": sorted({str(row.get("group_bookmaker") or row.get("bookmaker_key") or row.get("bookmaker") or "") for row in odds_rows if str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"}}),
        "selected_bookmaker_by_event_market": selected_bookmaker_by_event_market(odds_rows),
        "selected_bookmaker_by_event_market_detail": selected_bookmaker_by_event_market_detail(odds_rows),
        "selected_bookmaker_overround_rank_counts": dict(Counter(str(row.get("selected_bookmaker_overround_rank") or "") for row in odds_rows if str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"})),
        "selected_bookmaker_lowest_overround_rows": sum(1 for row in odds_rows if str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"} and _truthy(row.get("selected_bookmaker_lowest_overround"))),
        "provider_market_types": dict(Counter(str(row.get("market_type") or row.get("external_market_type") or "") for row in odds_rows)),
        "provider_leagues": sorted({str(row.get("league") or "") for row in odds_rows if row.get("league")}),
        "valid_groups": validation_summary.get("valid_groups", 0),
        "invalid_rows": validation_summary.get("invalid_rows", 0),
        "validation_valid": bool(validation_summary.get("valid")),
        "overround_min": min(overrounds) if overrounds else None,
        "overround_max": max(overrounds) if overrounds else None,
        "overround_avg": sum(overrounds) / len(overrounds) if overrounds else None,
        "timestamp_min": timestamps[0] if timestamps else "",
        "timestamp_max": timestamps[-1] if timestamps else "",
        "start_time_min": starts[0] if starts else "",
        "start_time_max": starts[-1] if starts else "",
        "pm_football_markets": len(markets),
        "pm_football_markets_filtered": len(filter_result.get("supported_markets") or []),
        "pm_universe_filter_summary": filter_result.get("summary") or {},
        "pm_orderbooks": len(orderbooks),
        "pm_valid_books": len(valid_books),
        "pm_valid_book_rate": len(valid_books) / len(orderbooks) if orderbooks else 0.0,
        "pm_market_type_distribution": dict(Counter(str(market.get("market_type") or "") for market in markets)),
        "pm_orderbook_spread_min": min(spreads) if spreads else None,
        "pm_orderbook_spread_max": max(spreads) if spreads else None,
        "pm_orderbook_depth_min": min(depths) if depths else None,
        "pm_orderbook_depth_max": max(depths) if depths else None,
        "fair_value_rows": len(fair_value_rows),
        "matched_high_confidence": len(high_confidence),
        "research_candidates": len(candidate_rows),
        "eligible_for_paper": sum(1 for row in fair_value_rows if _truthy(row.get("eligible_for_paper"))),
        "candidate_distribution": dict(Counter("buy" if _truthy(row.get("candidate_buy")) else "sell" if _truthy(row.get("candidate_sell")) else "other" for row in candidate_rows)),
        "matched_provider_events": len(provider_events & matched_provider_events),
        "unmatched_provider_events": sorted(provider_events - matched_provider_events),
        "unmatched_pm_markets": unmatched_pm_markets[:50],
        "validation_failure_reasons": validation_failure_reasons(warning_counts, provider_events, markets),
        "provider_mode": provider_meta.get("provider_mode") or (provider_meta.get("parameters") or {}).get("provider_mode") or "",
        "response_status_code": provider_meta.get("response_status_code") or (provider_meta.get("parameters") or {}).get("response_status_code"),
        "response_headers_safe": provider_meta.get("response_headers_safe") or (provider_meta.get("parameters") or {}).get("response_headers_safe") or {},
        "paper_mode": bool((provider_meta.get("effective_config") or {}).get("paper_mode", True)),
        "live_trading_enabled": bool((provider_meta.get("effective_config") or {}).get("live_trading_enabled", False)),
        "config_hash": provider_meta.get("config_hash"),
    }


def selected_bookmaker_by_event_market(rows: list[dict[str, Any]]) -> dict[str, str]:
    output: dict[str, str] = {}
    for row in rows:
        key = "|".join(
            [
                str(row.get("event_name") or ""),
                str(row.get("market_type") or ""),
                str(row.get("line") or ""),
            ]
        )
        bookmaker = str(row.get("group_bookmaker") or row.get("bookmaker_key") or row.get("bookmaker") or "")
        if bookmaker and str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"}:
            output.setdefault(key, bookmaker)
    return output


def selected_bookmaker_by_event_market_detail(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = "|".join(
            [
                str(row.get("event_name") or ""),
                str(row.get("market_type") or ""),
                str(row.get("line") or ""),
            ]
        )
        bookmaker = str(row.get("group_bookmaker") or row.get("bookmaker_key") or row.get("bookmaker") or "")
        if bookmaker and str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"}:
            output.setdefault(
                key,
                {
                    "bookmaker": bookmaker,
                    "selection_reason": row.get("selection_reason", ""),
                    "selected_bookmaker_group_overround": row.get("selected_bookmaker_group_overround", ""),
                    "selected_bookmaker_overround_rank": row.get("selected_bookmaker_overround_rank", ""),
                    "selected_bookmaker_lowest_overround": row.get("selected_bookmaker_lowest_overround", ""),
                },
            )
    return output


def validation_failure_reasons(warning_counts: dict[str, Any], provider_events: set[str], markets: list[dict[str, Any]]) -> list[str]:
    reasons = []
    for code in ("DUPLICATE_OUTCOME_WITHIN_BOOKMAKER_GROUP", "OVERROUND_TOO_HIGH", "MARKET_GROUP_INCOMPLETE", "UNKNOWN_MARKET_TYPE", "MARKET_LINE_MISSING"):
        if int(warning_counts.get(code, 0) or 0) > 0:
            reasons.append(code)
    if not provider_events:
        reasons.append("NO_PROVIDER_COVERAGE")
    if not markets:
        reasons.append("NO_PM_FOOTBALL_MARKETS")
    return reasons


def event_coverage_rows(odds_rows: list[dict[str, Any]], fair_value_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    matched_events = {str(row.get("external_event_name") or "") for row in fair_value_rows if row.get("external_event_name")}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in odds_rows:
        grouped[str(row.get("event_name") or "")].append(row)
    output: list[dict[str, Any]] = []
    for event_name, rows in sorted(grouped.items()):
        output.append(
            {
                "event_name": event_name,
                "provider_rows": len(rows),
                "bookmakers": ",".join(sorted({str(row.get("bookmaker") or "") for row in rows if row.get("bookmaker")})),
                "market_types": ",".join(sorted({str(row.get("market_type") or row.get("external_market_type") or "") for row in rows})),
                "league": rows[0].get("league", ""),
                "start_time": rows[0].get("start_time", ""),
                "matched_in_latest_fair_value": event_name in matched_events,
                "unmatched_provider_event": event_name not in matched_events,
            }
        )
    return output


def save_coverage_report(rows: list[dict[str, Any]], metrics: dict[str, Any], config: EffectiveConfig, data_dir: Path, *, odds_path: Path, command: str) -> dict[str, Path]:
    reports_dir = profile_reports_dir(data_dir, "football_only")
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    csv_path = reports_dir / f"football_odds_provider_coverage_{stamp}.csv"
    md_path = reports_dir / f"football_odds_provider_coverage_{stamp}.md"
    meta_path = reports_dir / f"football_odds_provider_coverage_{stamp}.meta.json"
    _write_csv(csv_path, rows)
    md_path.write_text(render_coverage_markdown(metrics, rows, config, odds_path), encoding="utf-8")
    meta_payload = {"generated_at": datetime.now(timezone.utc).isoformat(), "config_hash": config.config_hash, "metrics": metrics, "odds_csv": str(odds_path), "safety_flags": safety_flags(config), "csv": str(csv_path), "markdown": str(md_path)}
    meta_path.write_text(json.dumps(meta_payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    run_meta = {
        "generated_at": meta_payload["generated_at"],
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored provider odds CSV", "stored football universe/orderbooks/fair value"],
        "command": command,
        "parameters": {"odds_csv": str(odds_path)},
        "universe_profile": "football_only",
        "filters_applied": {"football_only": True},
        "errors": [],
    }
    return {
        "csv": csv_path,
        "markdown": md_path,
        "meta_json": meta_path,
        "csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta),
        "markdown_meta": write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta),
    }


def render_coverage_markdown(metrics: dict[str, Any], rows: list[dict[str, Any]], config: EffectiveConfig, odds_path: Path) -> str:
    return "\n".join(
        [
            "# Football odds provider coverage",
            "",
            f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
            f"config_hash: `{config.config_hash}`",
            f"odds_csv: `{odds_path}`",
            "",
            "## Metrics",
            *[f"- {key}: {value}" for key, value in metrics.items()],
            "",
            "## Event coverage",
            _markdown_table(rows, ["event_name", "provider_rows", "bookmakers", "market_types", "matched_in_latest_fair_value", "unmatched_provider_event"]),
            "",
            "## Safety",
            *[f"- {key}: {value}" for key, value in safety_flags(config).items()],
            "",
            "Safety: coverage/reporting only; no trading, no orders, no wallet, no authenticated Polymarket endpoints.",
            "",
        ]
    )


def safety_flags(config: EffectiveConfig) -> dict[str, Any]:
    return {
        "paper_mode": bool(config.paper_mode),
        "live_trading_enabled": bool(config.live_trading_enabled),
        "read_only_provider_odds": True,
        "polymarket_authenticated_endpoints": False,
        "orders_enabled": False,
        "wallet_required": False,
        "broker_used": False,
        "paper_execution_used": False,
    }


def _load_csv(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _load_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = list(dict.fromkeys(key for row in rows for key in row.keys())) or ["event_name"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(row.get(key, "")) for key in fieldnames})


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _float(value: Any) -> float | None:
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


__all__ = ["coverage_metrics", "event_coverage_rows", "generate_football_odds_coverage", "render_coverage_markdown"]
