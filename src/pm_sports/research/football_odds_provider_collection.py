"""Collect and persist read-only football odds from external providers."""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.clients.odds_provider_base import MissingOddsAPIKeyError
from pm_sports.clients.the_odds_api_client import FOOTBALL_ODDS_COLUMNS, TheOddsAPIClient
from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.math.odds_math import enrich_external_group_fields, external_odds_group_key
from pm_sports.research.football_odds_validation import validate_football_odds_csv


def collect_football_odds(
    *,
    provider: str,
    sport_key: str,
    regions: str,
    markets: str,
    odds_format: str,
    bookmakers: str | None,
    mock: bool,
    config: EffectiveConfig,
    mock_fixture_path: str | Path | None = None,
    api_key: str | None = None,
    bookmaker_priority: list[str] | None = None,
    max_bookmakers_per_event: int | None = None,
    bookmaker_selection_mode: str | None = None,
    command: str = "collect-football-odds",
    validate: bool = True,
) -> dict[str, Any]:
    if provider != "the_odds_api":
        raise ValueError(f"unsupported odds provider: {provider}")
    client = TheOddsAPIClient(
        api_key=api_key,
        mock=mock,
        timeout=config.data_collection_request_timeout_seconds,
        mock_fixture_path=mock_fixture_path,
    )
    raw = client.get_odds(sport_key=sport_key, regions=regions, markets=markets, odds_format=odds_format, bookmakers=bookmakers)
    request_timestamp = datetime.now(timezone.utc).isoformat()
    normalized = client.normalize_odds_with_warnings(raw)
    selection_mode = (bookmaker_selection_mode or config.odds_provider_default_bookmaker_selection_mode or "all").strip().lower()
    selection = apply_bookmaker_selection(
        normalized.rows,
        mode=selection_mode,
        bookmakers=bookmakers,
        bookmaker_priority=bookmaker_priority if bookmaker_priority is not None else config.odds_provider_bookmaker_priority,
        max_bookmakers_per_event=max_bookmakers_per_event if max_bookmakers_per_event is not None else config.odds_provider_max_bookmakers_per_event,
    )
    selected_rows = [enrich_external_group_fields(row) for row in selection["rows"]]
    paths = save_the_odds_api_football_odds(
        raw,
        selected_rows,
        normalized.warnings,
        config,
        config.resolved_data_dir(),
        parameters={
            "provider": provider,
            "provider_mode": "mock" if mock else "real",
            "sport_key": sport_key,
            "regions": regions,
            "markets": markets,
            "odds_format": odds_format,
            "bookmakers": bookmakers,
            "mock": mock,
            "request_timestamp": request_timestamp,
            "response_status_code": client.last_response_status_code,
            "response_headers_safe": client.last_response_headers_safe,
            "bookmaker_priority": bookmaker_priority if bookmaker_priority is not None else config.odds_provider_bookmaker_priority,
            "max_bookmakers_per_event": max_bookmakers_per_event if max_bookmakers_per_event is not None else config.odds_provider_max_bookmakers_per_event,
            "bookmaker_selection_mode": selection_mode,
            "raw_provider_rows": len(normalized.rows),
            "rows_after_selection": len(selection["rows"]),
            "filtered_out_rows": len(selection["filtered_out_rows"]),
            "selected_bookmakers": selection["selected_bookmakers"],
            "bookmakers_available": sorted({str(row.get("bookmaker_key") or row.get("bookmaker") or "") for row in normalized.rows}),
        },
        command=command,
    )
    validation: dict[str, Any] | None = None
    if validate:
        _, summary, validation_paths = validate_football_odds_csv(
            paths["latest_csv"],
            config,
            config.resolved_data_dir(),
            command=command,
            parameters={"odds_csv": str(paths["latest_csv"]), "provider": provider, "mock": mock},
        )
        validation = {"summary": summary, "paths": validation_paths}
    return {
        "raw": raw,
        "raw_rows_normalized": normalized.rows,
        "rows": selected_rows,
        "filtered_out_rows": selection["filtered_out_rows"],
        "selection": selection,
        "warnings": normalized.warnings,
        "paths": paths,
        "validation": validation,
        "provider_metadata": {
            "provider": provider,
            "provider_mode": "mock" if mock else "real",
            "request_timestamp": request_timestamp,
            "response_status_code": client.last_response_status_code,
            "response_headers_safe": client.last_response_headers_safe,
            "bookmaker_selection_mode": selection_mode,
            "selected_bookmakers": selection["selected_bookmakers"],
            "bookmakers_available": sorted({str(row.get("bookmaker_key") or row.get("bookmaker") or "") for row in normalized.rows}),
        },
    }


def apply_bookmaker_selection(
    rows: list[dict[str, Any]],
    *,
    mode: str,
    bookmakers: str | None,
    bookmaker_priority: list[str],
    max_bookmakers_per_event: int,
) -> dict[str, Any]:
    mode = (mode or "all").strip().lower()
    if mode not in {"all", "filter", "priority", "consensus_ready"}:
        raise ValueError(f"unsupported bookmaker_selection_mode: {mode}")
    requested = _split_csv(bookmakers)
    priority = [item.strip().lower() for item in bookmaker_priority if str(item).strip()]
    output: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []
    selected_bookmakers: set[str] = set()
    if mode == "all":
        group_overrounds = _bookmaker_group_overrounds(rows)
        for row in rows:
            enriched = _with_overround_rank(row, group_overrounds, selected=True, reason="ALL_BOOKMAKERS_INCLUDED")
            output.append(enriched)
            selected_bookmakers.add(_bookmaker_identity(enriched))
        return {"rows": output, "filtered_out_rows": filtered, "selected_bookmakers": sorted(selected_bookmakers)}
    if mode == "filter":
        allowed = set(requested)
        group_overrounds = _bookmaker_group_overrounds(rows)
        for row in rows:
            identity = _bookmaker_identity(row)
            if not allowed or identity in allowed or str(row.get("bookmaker", "")).strip().lower() in allowed:
                enriched = _with_overround_rank(row, group_overrounds, selected=True, reason="BOOKMAKER_FILTER_INCLUDED")
                output.append(enriched)
                selected_bookmakers.add(identity)
            else:
                filtered.append(_with_overround_rank(row, group_overrounds, selected=False, reason="FILTERED_OUT_BOOKMAKER_FILTER"))
        return {"rows": output, "filtered_out_rows": filtered, "selected_bookmakers": sorted(selected_bookmakers)}

    if mode == "consensus_ready":
        group_overrounds = _bookmaker_group_overrounds(rows)
        for row in rows:
            enriched = _with_overround_rank(row, group_overrounds, selected=False, reason="CONSENSUS_READY_ALL_BOOKMAKERS_RETAINED")
            output.append(enriched)
        return {"rows": output, "filtered_out_rows": filtered, "selected_bookmakers": []}

    grouped: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(_selection_group_key(row), []).append(row)
    for group_rows in grouped.values():
        group_overrounds = _bookmaker_group_overrounds(group_rows)
        by_bookmaker: dict[str, list[dict[str, Any]]] = {}
        for row in group_rows:
            by_bookmaker.setdefault(_bookmaker_identity(row), []).append(row)
        ordered = sorted(by_bookmaker, key=lambda bookmaker: priority.index(bookmaker) if bookmaker in priority else len(priority) + sorted(by_bookmaker).index(bookmaker))
        selected = set(ordered[:1])
        if priority:
            priority_available = [bookmaker for bookmaker in priority if bookmaker in by_bookmaker]
            if priority_available:
                selected = {priority_available[0]}
        for bookmaker, bookmaker_rows in by_bookmaker.items():
            keep = bookmaker in selected
            for row in bookmaker_rows:
                if keep:
                    enriched = _with_overround_rank(row, group_overrounds, selected=True, reason="PRIORITY_BOOKMAKER_SELECTED")
                    output.append(enriched)
                    selected_bookmakers.add(bookmaker)
                else:
                    filtered.append(_with_overround_rank(row, group_overrounds, selected=False, reason="FILTERED_OUT_PRIORITY_BOOKMAKER"))
    return {"rows": output, "filtered_out_rows": filtered, "selected_bookmakers": sorted(selected_bookmakers)}


def save_the_odds_api_football_odds(
    raw: Any,
    rows: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    parameters: dict[str, Any],
    command: str,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw_dir = data_dir / "raw" / "external_odds" / "the_odds_api"
    processed_dir = data_dir / "processed" / "external_odds"
    reports_dir = profile_reports_dir(data_dir, "football_only")
    raw_dir.mkdir(parents=True, exist_ok=True)
    processed_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    raw_json = raw_dir / f"odds_{stamp}.json"
    processed_csv = processed_dir / f"the_odds_api_football_odds_{stamp}.csv"
    latest_csv = processed_dir / "the_odds_api_football_odds_latest.csv"
    report_csv = reports_dir / f"the_odds_api_football_odds_{stamp}.csv"
    report_md = reports_dir / f"the_odds_api_football_odds_{stamp}.md"
    report_meta_json = reports_dir / f"the_odds_api_football_odds_{stamp}.meta.json"

    raw_json.write_text(json.dumps(raw, indent=2, sort_keys=True, default=str), encoding="utf-8")
    _write_ordered_csv(processed_csv, rows)
    _write_ordered_csv(latest_csv, rows)
    _write_ordered_csv(report_csv, rows)
    metrics = odds_collection_metrics(rows, warnings, parameters=parameters)
    report_md.write_text(render_collection_markdown(metrics, rows, warnings, config), encoding="utf-8")

    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["The Odds API v4 /sports/{sport}/odds read-only" if not parameters.get("mock") else "local mock fixture"],
        "command": command,
        "parameters": parameters,
        "provider": parameters.get("provider", "the_odds_api"),
        "provider_mode": parameters.get("provider_mode") or ("mock" if parameters.get("mock") else "real"),
        "sport_key": parameters.get("sport_key"),
        "regions": parameters.get("regions"),
        "markets": parameters.get("markets"),
        "odds_format": parameters.get("odds_format"),
        "bookmakers": parameters.get("bookmakers"),
        "request_timestamp": parameters.get("request_timestamp"),
        "response_status_code": parameters.get("response_status_code"),
        "response_headers_safe": parameters.get("response_headers_safe") or {},
        "universe_profile": "football_only",
        "filters_applied": {"football_only": True, "provider": "the_odds_api"},
        "errors": warnings,
        "safety_flags": safety_flags(config),
    }
    sidecars = {
        "raw_json_meta": write_artifact_metadata(raw_json, row_count=len(raw if isinstance(raw, list) else []), run_meta=run_meta),
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(rows), run_meta=run_meta),
        "latest_csv_meta": write_artifact_metadata(latest_csv, row_count=len(rows), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(rows), run_meta=run_meta),
        "report_md_meta": write_artifact_metadata(report_md, row_count=len(rows), run_meta=run_meta),
    }
    report_meta_json.write_text(
        json.dumps(
            {
                "generated_at": run_meta["generated_at"],
                "config_hash": config.config_hash,
                "metrics": metrics,
                "paths": {
                    "raw_json": str(raw_json),
                    "processed_csv": str(processed_csv),
                    "latest_csv": str(latest_csv),
                    "report_csv": str(report_csv),
                    "report_markdown": str(report_md),
                },
                "parameters": parameters,
                "provider": parameters.get("provider", "the_odds_api"),
                "provider_mode": parameters.get("provider_mode") or ("mock" if parameters.get("mock") else "real"),
                "request_timestamp": parameters.get("request_timestamp"),
                "response_status_code": parameters.get("response_status_code"),
                "response_headers_safe": parameters.get("response_headers_safe") or {},
                "safety_flags": safety_flags(config),
                "warnings": warnings,
            },
            indent=2,
            sort_keys=True,
            default=str,
        ),
        encoding="utf-8",
    )
    return {
        "raw_json": raw_json,
        "processed_csv": processed_csv,
        "latest_csv": latest_csv,
        "report_csv": report_csv,
        "report_markdown": report_md,
        "report_meta_json": report_meta_json,
        **sidecars,
    }


def odds_collection_metrics(rows: list[dict[str, Any]], warnings: list[dict[str, Any]], *, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
    parameters = parameters or {}
    warning_counts = Counter(str(item.get("code") or "WARNING") for item in warnings)
    groups = {external_odds_group_key(row) for row in rows}
    valid_group_keys = {external_odds_group_key(row) for row in rows if row.get("market_type") and row.get("decimal_odds")}
    return {
        "raw_provider_rows": int(parameters.get("raw_provider_rows") or len(rows)),
        "rows_after_selection": len(rows),
        "rows": len(rows),
        "groups": len(groups),
        "valid_groups": len(valid_group_keys),
        "warnings": len(warnings),
        "warning_counts": dict(warning_counts),
        "bookmakers": sorted({str(row.get("bookmaker") or "") for row in rows if row.get("bookmaker")}),
        "selected_bookmakers": sorted({str(row.get("bookmaker_key") or row.get("bookmaker") or "") for row in rows if str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"}}),
        "selected_overround_rank_counts": dict(Counter(str(row.get("selected_bookmaker_overround_rank") or "") for row in rows if str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"})),
        "selected_lowest_overround_rows": sum(1 for row in rows if str(row.get("bookmaker_selected", "")).lower() in {"true", "1", "yes"} and _truthy(row.get("selected_bookmaker_lowest_overround"))),
        "filtered_out_rows": int(parameters.get("filtered_out_rows") or 0),
        "markets": dict(Counter(str(row.get("market_type") or "") for row in rows)),
    }


def render_collection_markdown(metrics: dict[str, Any], rows: list[dict[str, Any]], warnings: list[dict[str, Any]], config: EffectiveConfig) -> str:
    lines = [
        "# The Odds API football odds collection",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "## Summary",
        *[f"- {key}: {value}" for key, value in metrics.items()],
        "",
        "## Sample rows",
        _markdown_table(rows[:20], ["event_name", "bookmaker", "market_type", "outcome", "decimal_odds", "line", "start_time"]),
        "",
        "## Warnings",
        _markdown_table(warnings[:20], ["code", "event_id", "bookmaker", "market", "outcome", "message"]),
        "",
        "## Safety",
        *[f"- {key}: {value}" for key, value in safety_flags(config).items()],
        "",
        "Safety: external odds read-only collection only; no Polymarket auth, no trading, no orders, no wallet, no broker, no paper execution.",
        "",
    ]
    return "\n".join(lines)


def safety_flags(config: EffectiveConfig) -> dict[str, Any]:
    return {
        "paper_mode": bool(config.paper_mode),
        "live_trading_enabled": bool(config.live_trading_enabled),
        "read_only_odds": True,
        "polymarket_authenticated_endpoints": False,
        "orders_enabled": False,
        "wallet_required": False,
        "broker_used": False,
        "paper_execution_used": False,
    }


def _split_csv(value: str | None) -> list[str]:
    return [part.strip().lower() for part in str(value or "").split(",") if part.strip()]


def _bookmaker_identity(row: dict[str, Any]) -> str:
    return str(row.get("bookmaker_key") or row.get("bookmaker") or "").strip().lower()


def _selection_group_key(row: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    market_type = str(row.get("market_type") or "").strip().lower()
    line = str(row.get("line") or "").strip().lower() if market_type == "over_under" else ""
    return (
        str(row.get("provider_event_id") or row.get("event_id_external") or row.get("event_name") or "").strip().lower(),
        str(row.get("start_time") or "").strip().lower(),
        str(row.get("sport") or "").strip().lower(),
        str(row.get("league") or "").strip().lower(),
        market_type,
        line,
    )


def _bookmaker_group_overrounds(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_bookmaker: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_bookmaker.setdefault(_bookmaker_identity(row), []).append(row)
    overrounds: dict[str, float] = {}
    for bookmaker, bookmaker_rows in by_bookmaker.items():
        probs: list[float] = []
        for row in bookmaker_rows:
            try:
                odds = float(row.get("decimal_odds") or 0)
            except (TypeError, ValueError):
                odds = 0.0
            if odds > 1.0:
                probs.append(1.0 / odds)
        if probs:
            overrounds[bookmaker] = sum(probs) - 1.0
    ordered = sorted(overrounds.items(), key=lambda item: (item[1], item[0]))
    ranks = {bookmaker: index + 1 for index, (bookmaker, _) in enumerate(ordered)}
    return {
        bookmaker: {
            "overround": overround,
            "rank": ranks[bookmaker],
            "is_lowest": ranks[bookmaker] == 1,
        }
        for bookmaker, overround in overrounds.items()
    }


def _with_overround_rank(row: dict[str, Any], group_overrounds: dict[str, dict[str, Any]], *, selected: bool, reason: str) -> dict[str, Any]:
    identity = _bookmaker_identity(row)
    rank_info = group_overrounds.get(identity) or {}
    return dict(
        row,
        bookmaker_selected=selected,
        selection_reason=reason,
        selected_bookmaker_group_overround=rank_info.get("overround", ""),
        selected_bookmaker_overround_rank=rank_info.get("rank", ""),
        selected_bookmaker_lowest_overround=rank_info.get("is_lowest", ""),
    )


def _write_ordered_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    columns = list(dict.fromkeys([*FOOTBALL_ODDS_COLUMNS, *(key for row in rows for key in row.keys())]))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in columns})


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes", "y"}


def _markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


__all__ = [
    "MissingOddsAPIKeyError",
    "apply_bookmaker_selection",
    "collect_football_odds",
    "odds_collection_metrics",
    "render_collection_markdown",
    "save_the_odds_api_football_odds",
]
