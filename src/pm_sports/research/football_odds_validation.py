"""Football external odds CSV validation.

Research-only: local CSV input only; no broker, no orders, no authenticated APIs.
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.loaders import load_external_odds_csv
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.data.schemas import EXTERNAL_ODDS_COLUMN_ALIASES, REQUIRED_EXTERNAL_ODDS_COLUMNS
from pm_sports.math.odds_math import external_odds_group_key, normalize_external_market_type
from pm_sports.research.football_matching import parse_datetime


VALIDATION_WARNING_CODES = {
    "ODDS_MISSING_OUTCOME",
    "INVALID_DECIMAL_ODDS",
    "MARKET_GROUP_INCOMPLETE",
    "OVERROUND_TOO_HIGH",
    "UNKNOWN_MARKET_TYPE",
    "DUPLICATE_OUTCOME",
    "START_TIME_MISSING",
    "TEAM_NAME_MISSING",
    "LINE_MISSING",
    "POSSIBLE_TIME_MISMATCH",
}
ACCEPTED_VALIDATION_MARKET_TYPES = {
    "1x2",
    "two_way",
    "match_winner",
    "over_under",
    "tournament_winner",
    "to_advance",
    "next_goal",
}
VALIDATED_ODDS_COLUMNS = [
    "timestamp",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "external_market_type",
    "bookmaker",
    "external_outcome",
    "decimal_odds",
    "line",
    "handicap",
    "source",
    "notes",
    "market_type",
    "outcome",
    "event_id_external",
    "is_live",
    "period",
    "implied_prob_raw",
    "implied_prob_devigged",
    "overround",
    "valid_market_group",
    "warning",
    "validation_warnings",
    "validation_valid",
]


def validate_football_odds_csv(
    odds_csv: str | Path,
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    command: str = "validate-football-odds-csv",
    parameters: dict[str, Any] | None = None,
    max_reasonable_overround: float = 0.15,
    save_artifacts: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Path]]:
    """Validate, normalize, de-vig, and optionally persist a football odds CSV."""
    source = Path(odds_csv)
    schema_missing = _missing_columns(source)
    if schema_missing:
        rows: list[dict[str, Any]] = []
        summary = _summary(rows, valid=False, source_csv=source, schema_missing=schema_missing)
        paths = save_validation_report(rows, summary, config, data_dir, source_csv=source, command=command, parameters=parameters) if save_artifacts else {}
        return rows, summary, paths

    rows = load_external_odds_csv(source)
    rows = [_enrich_validation_row(row) for row in rows]
    group_warnings = _group_validation_warnings(rows, max_reasonable_overround=max_reasonable_overround)
    event_time_warnings = _possible_time_mismatch_warnings(rows)

    for row in rows:
        codes = set(_row_validation_warnings(row))
        codes.update(group_warnings.get(external_odds_group_key(row), set()))
        codes.update(event_time_warnings.get(_event_identity_without_time(row), set()))
        if row.get("warning"):
            codes.update(_codes_from_devig_warning(str(row.get("warning"))))
        row["validation_warnings"] = ";".join(sorted(codes))
        row["validation_valid"] = not codes and bool(row.get("valid_market_group"))

    valid = bool(rows) and all(bool(row.get("validation_valid")) for row in rows)
    summary = _summary(rows, valid=valid, source_csv=source, schema_missing=[])
    paths = save_validation_report(rows, summary, config, data_dir, source_csv=source, command=command, parameters=parameters) if save_artifacts else {}
    return rows, summary, paths


def save_validation_report(
    rows: list[dict[str, Any]],
    summary: dict[str, Any],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    source_csv: str | Path,
    command: str,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    processed_dir = data_dir / "processed" / "external_odds"
    reports_dir = profile_reports_dir(data_dir, "football_only")
    processed_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    processed_csv = processed_dir / f"football_external_odds_validated_{stamp}.csv"
    latest_csv = processed_dir / "football_external_odds_validated_latest.csv"
    report_md = reports_dir / f"football_odds_validation_{stamp}.md"
    report_csv = reports_dir / f"football_odds_validation_{stamp}.csv"

    _write_ordered_csv(processed_csv, rows, VALIDATED_ODDS_COLUMNS)
    _write_ordered_csv(latest_csv, rows, VALIDATED_ODDS_COLUMNS)
    _write_ordered_csv(report_csv, rows, VALIDATED_ODDS_COLUMNS)
    report_md.write_text(render_validation_markdown(summary, rows, config), encoding="utf-8")
    run_meta = {
        "generated_at": summary["generated_at"],
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": [f"local CSV: {source_csv}"],
        "command": command,
        "parameters": parameters or {"odds_csv": str(source_csv)},
        "universe_profile": "football_only",
        "filters_applied": {"football_only": True},
        "validation_valid": summary["valid"],
        "warning_counts": summary["warning_counts"],
        "errors": [row for row in rows if row.get("validation_warnings")],
    }
    return {
        "processed_csv": processed_csv,
        "latest_csv": latest_csv,
        "report_csv": report_csv,
        "report_markdown": report_md,
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(rows), run_meta=run_meta),
        "latest_csv_meta": write_artifact_metadata(latest_csv, row_count=len(rows), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(rows), run_meta=run_meta),
        "report_markdown_meta": write_artifact_metadata(report_md, row_count=len(rows), run_meta=run_meta),
    }


def render_validation_markdown(summary: dict[str, Any], rows: list[dict[str, Any]], config: EffectiveConfig) -> str:
    lines = [
        "# Football odds CSV validation",
        "",
        f"generated_at: `{summary['generated_at']}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "## Summary",
        f"- valid: {summary['valid']}",
        f"- rows: {summary['rows']}",
        f"- groups: {summary['groups']}",
        f"- valid groups: {summary['valid_groups']}",
        f"- invalid rows: {summary['invalid_rows']}",
        f"- schema missing: {', '.join(summary['schema_missing']) if summary['schema_missing'] else 'none'}",
        "",
        "## Warning distribution",
        *([f"- {code}: {count}" for code, count in summary["warning_counts"].items()] or ["- none"]),
        "",
        "## De-vig summary",
        f"- rows with devig probability: {sum(1 for row in rows if row.get('implied_prob_devigged') is not None)}",
        f"- max overround: {summary['max_overround']}",
        "",
        "## Invalid examples",
        _markdown_table([row for row in rows if row.get("validation_warnings")][:20]),
        "",
        "Safety: local CSV validation only; no matching/trading/order execution.",
    ]
    if not summary["valid"]:
        lines.append("Invalid CSV: matching/fair-value steps must not proceed with this file.")
    return "\n".join(lines)


def _missing_columns(source: Path) -> list[str]:
    with source.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = set(reader.fieldnames or [])
    effective = set(fieldnames)
    for alias, canonical in EXTERNAL_ODDS_COLUMN_ALIASES.items():
        if alias in fieldnames:
            effective.add(canonical)
    return sorted(REQUIRED_EXTERNAL_ODDS_COLUMNS - effective)


def _enrich_validation_row(row: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(row)
    enriched["external_market_type"] = enriched.get("external_market_type") or enriched.get("market_type", "")
    enriched["external_outcome"] = enriched.get("external_outcome") or enriched.get("outcome", "")
    enriched["market_type"] = normalize_external_market_type(str(enriched.get("market_type", "")))
    enriched["external_market_type"] = normalize_external_market_type(str(enriched.get("external_market_type", "")))
    enriched.setdefault("notes", "")
    return enriched


def _row_validation_warnings(row: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    if str(row.get("sport", "")).strip().lower() not in {"football", "soccer"}:
        codes.add("UNKNOWN_MARKET_TYPE")
    market_type = normalize_external_market_type(str(row.get("market_type", "")))
    if market_type not in ACCEPTED_VALIDATION_MARKET_TYPES:
        codes.add("UNKNOWN_MARKET_TYPE")
    if not str(row.get("outcome", "")).strip():
        codes.add("ODDS_MISSING_OUTCOME")
    try:
        if float(row.get("decimal_odds", "")) <= 1.0:
            codes.add("INVALID_DECIMAL_ODDS")
    except (TypeError, ValueError):
        codes.add("INVALID_DECIMAL_ODDS")
    if not str(row.get("start_time", "")).strip() or parse_datetime(row.get("start_time")) is None:
        codes.add("START_TIME_MISSING")
    if not str(row.get("timestamp", "")).strip() or parse_datetime(row.get("timestamp")) is None:
        codes.add("POSSIBLE_TIME_MISMATCH")
    if market_type == "over_under" and not str(row.get("line", "")).strip():
        codes.add("LINE_MISSING")
    if market_type in {"1x2", "two_way", "match_winner", "over_under", "to_advance", "next_goal"}:
        if not str(row.get("home_team", "")).strip() or not str(row.get("away_team", "")).strip():
            codes.add("TEAM_NAME_MISSING")
    return codes


def _group_validation_warnings(rows: list[dict[str, Any]], *, max_reasonable_overround: float) -> dict[tuple[Any, ...], set[str]]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[external_odds_group_key(row)].append(row)
    output: dict[tuple[Any, ...], set[str]] = {}
    for key, group_rows in groups.items():
        codes: set[str] = set()
        market_type = normalize_external_market_type(str(group_rows[0].get("market_type", "")))
        outcomes = [str(row.get("outcome", "")).strip().lower() for row in group_rows if str(row.get("outcome", "")).strip()]
        unique = set(outcomes)
        if len(outcomes) != len(unique):
            codes.add("DUPLICATE_OUTCOME")
        if not _group_complete(market_type, unique):
            codes.add("MARKET_GROUP_INCOMPLETE")
        overrounds = [float(row["overround"]) for row in group_rows if row.get("overround") not in (None, "")]
        if overrounds and max(overrounds) > max_reasonable_overround:
            codes.add("OVERROUND_TOO_HIGH")
        output[key] = codes
    return output


def _group_complete(market_type: str, outcomes: set[str]) -> bool:
    normalized = {_normalize_outcome_name(outcome) for outcome in outcomes}
    if market_type == "1x2":
        return len(normalized) == 3 and "draw" in normalized
    if market_type in {"two_way", "match_winner", "to_advance"}:
        return len(normalized) == 2 or (market_type == "match_winner" and len(normalized) == 3 and "draw" in normalized)
    if market_type == "over_under":
        return {"over", "under"} <= normalized
    if market_type == "tournament_winner":
        return len(normalized) >= 2
    if market_type == "next_goal":
        return len(normalized) == 2 or {"home", "away", "no goal"} <= normalized
    return False


def _possible_time_mismatch_warnings(rows: list[dict[str, Any]]) -> dict[str, set[str]]:
    grouped: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        grouped[_event_identity_without_time(row)].add(str(row.get("start_time", "")).strip())
    return {key: {"POSSIBLE_TIME_MISMATCH"} for key, values in grouped.items() if len({value for value in values if value}) > 1}


def _event_identity_without_time(row: dict[str, Any]) -> str:
    return "|".join(str(row.get(field, "")).strip().lower() for field in ("event_id_external", "event_name", "home_team", "away_team", "sport", "league"))


def _codes_from_devig_warning(warning: str) -> set[str]:
    text = warning.lower()
    codes: set[str] = set()
    if "invalid decimal" in text:
        codes.add("INVALID_DECIMAL_ODDS")
    if "incomplete" in text:
        codes.add("MARKET_GROUP_INCOMPLETE")
    if "duplicate" in text:
        codes.add("DUPLICATE_OUTCOME")
    if "unsupported market_type" in text:
        codes.add("UNKNOWN_MARKET_TYPE")
    return codes


def _summary(rows: list[dict[str, Any]], *, valid: bool, source_csv: Path, schema_missing: list[str]) -> dict[str, Any]:
    warning_counts = Counter(code for row in rows for code in str(row.get("validation_warnings", "")).split(";") if code)
    group_keys = {external_odds_group_key(row) for row in rows}
    overrounds = [float(row["overround"]) for row in rows if row.get("overround") not in (None, "")]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_csv": str(source_csv),
        "valid": bool(valid),
        "rows": len(rows),
        "groups": len(group_keys),
        "valid_groups": len({external_odds_group_key(row) for row in rows if row.get("valid_market_group")}),
        "invalid_rows": sum(1 for row in rows if row.get("validation_warnings")),
        "warning_counts": dict(warning_counts),
        "schema_missing": schema_missing,
        "max_overround": round(max(overrounds), 6) if overrounds else None,
    }


def _normalize_outcome_name(value: str) -> str:
    text = str(value or "").strip().lower()
    return {"x": "draw", "tie": "draw", "home team": "home", "away team": "away", "no_goal": "no goal", "none": "no goal"}.get(text, text)


def _write_ordered_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column, "")) for column in columns})


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No rows._"
    columns = ["event_name", "bookmaker", "external_market_type", "external_outcome", "decimal_odds", "line", "validation_warnings"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


__all__ = [
    "VALIDATED_ODDS_COLUMNS",
    "VALIDATION_WARNING_CODES",
    "render_validation_markdown",
    "save_validation_report",
    "validate_football_odds_csv",
]
