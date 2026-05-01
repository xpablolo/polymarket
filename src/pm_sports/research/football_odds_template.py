"""Football manual odds template generation.

Research-only: public/read-only Polymarket data plus local CSV output.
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
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.research.market_quality import quality_score


FOOTBALL_ODDS_TEMPLATE_COLUMNS = [
    "pm_market_id",
    "pm_event_id",
    "pm_slug",
    "pm_question",
    "pm_market_type",
    "pm_outcome",
    "pm_token_id",
    "pm_start_time",
    "pm_end_time",
    "pm_best_bid",
    "pm_best_ask",
    "pm_mid",
    "pm_spread",
    "pm_depth_top",
    "pm_liquidity",
    "pm_volume_24h",
    "pm_resolution_source",
    "pm_description",
    "pm_rules",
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
    "manual_review_required",
    "suggested_reason",
    "matching_notes",
]


def build_football_odds_template_rows(
    markets: list[dict[str, Any]],
    snapshots: list[dict[str, Any]],
    config: EffectiveConfig,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    snapshots_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for snapshot in snapshots:
        snapshots_by_market[str(snapshot.get("market_id", ""))].append(snapshot)

    rows: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for market in markets:
        reason = _market_exclusion_reason(market)
        market_snaps = snapshots_by_market.get(str(market.get("market_id", "")), [])
        if reason:
            excluded.append(_excluded_example(market, reason))
            continue
        if not market_snaps:
            excluded.append(_excluded_example(market, "NO_ORDERBOOK_SNAPSHOT"))
            continue
        usable_snaps = [snap for snap in market_snaps if _snapshot_is_candidate(snap, config)]
        if not usable_snaps:
            excluded.append(_excluded_example(market, "NO_USABLE_BID_ASK_DEPTH_OR_SPREAD"))
            continue
        score = quality_score(market, snapshots)
        for snapshot in usable_snaps:
            rows.append(_template_row(market, snapshot, score))

    rows.sort(
        key=lambda row: (
            float(row.get("_quality_score") or 0.0),
            float(row.get("pm_volume_24h") or 0.0),
            float(row.get("pm_liquidity") or 0.0),
            -float(row.get("pm_spread") or 999.0),
        ),
        reverse=True,
    )
    for row in rows:
        row.pop("_quality_score", None)

    meta = {
        "markets_considered": len(markets),
        "candidate_exported": len(rows),
        "market_type_distribution": dict(Counter(str(row.get("pm_market_type", "unknown")) for row in rows)),
        "warnings": [],
        "examples_excluded": excluded[:20],
    }
    if not rows:
        meta["warnings"].append("NO_CANDIDATE_MARKETS_EXPORTED")
    return rows, meta


def save_football_odds_template(
    rows: list[dict[str, Any]],
    template_meta: dict[str, Any],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    output: str | Path | None = None,
    command: str = "football-odds-template",
    parameters: dict[str, Any] | None = None,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manual_dir = data_dir / "manual_odds"
    reports_dir = profile_reports_dir(data_dir, "football_only")
    manual_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    output_path = Path(str(output).replace("<timestamp>", stamp)) if output else manual_dir / f"football_odds_template_{stamp}.csv"
    if not output_path.is_absolute():
        output_path = Path.cwd() / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report_csv = reports_dir / f"football_odds_template_{stamp}.csv"
    report_md = reports_dir / f"football_odds_template_{stamp}.md"

    _write_ordered_csv(output_path, rows, FOOTBALL_ODDS_TEMPLATE_COLUMNS)
    _write_ordered_csv(report_csv, rows, FOOTBALL_ODDS_TEMPLATE_COLUMNS)
    report_md.write_text(render_template_markdown(rows, template_meta, config), encoding="utf-8")
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["public Gamma events/markets", "public CLOB /book snapshots"],
        "command": command,
        "parameters": parameters or {},
        "universe_profile": "football_only",
        "filters_applied": {"football_only": True, "require_enable_order_book": True},
        "paper_mode": config.paper_mode,
        "live_trading_enabled": config.live_trading_enabled,
        "template_meta": template_meta,
        "errors": [],
    }
    return {
        "csv": output_path,
        "report_csv": report_csv,
        "report_markdown": report_md,
        "csv_meta": write_artifact_metadata(output_path, row_count=len(rows), run_meta=run_meta),
        "report_csv_meta": write_artifact_metadata(report_csv, row_count=len(rows), run_meta=run_meta),
        "report_markdown_meta": write_artifact_metadata(report_md, row_count=len(rows), run_meta=run_meta),
    }


def render_template_markdown(rows: list[dict[str, Any]], template_meta: dict[str, Any], config: EffectiveConfig) -> str:
    lines = [
        "# Football odds template report",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        f"paper_mode: `{config.paper_mode}`",
        f"live_trading_enabled: `{config.live_trading_enabled}`",
        "",
        "## Summary",
        f"- markets considered: {template_meta.get('markets_considered', 0)}",
        f"- candidate rows exported: {template_meta.get('candidate_exported', 0)}",
        "",
        "## Market type distribution",
        *([f"- {key}: {value}" for key, value in template_meta.get("market_type_distribution", {}).items()] or ["- none"]),
        "",
        "## Top 20 exported",
        _markdown_table(rows[:20]),
        "",
        "## Warnings",
        *([f"- {warning}" for warning in template_meta.get("warnings", [])] or ["- none"]),
        "",
        "## Examples excluded",
        _markdown_table(template_meta.get("examples_excluded", [])),
        "",
        "## Effective config",
        "```json",
        json.dumps(config.to_dict(), indent=2, sort_keys=True, default=str),
        "```",
        "",
        "Safety: public/read-only data and manual CSV output only; no orders, no wallet, no keys.",
    ]
    return "\n".join(lines)


def _market_exclusion_reason(market: dict[str, Any]) -> str:
    if str(market.get("sport", "")).lower() != "football":
        return "NOT_FOOTBALL"
    if not market.get("enable_order_book"):
        return "ENABLE_ORDER_BOOK_FALSE"
    if not market.get("clobTokenIds"):
        return "NO_CLOB_TOKEN_IDS"
    if str(market.get("market_type_confidence", "low")).lower() not in {"medium", "high"}:
        return "LOW_MARKET_TYPE_CONFIDENCE"
    if float(market.get("liquidity") or 0.0) <= 0.0:
        return "NON_POSITIVE_LIQUIDITY"
    if float(market.get("volume_24h") or 0.0) <= 0.0:
        return "NON_POSITIVE_VOLUME"
    return ""


def _snapshot_is_candidate(snapshot: dict[str, Any], config: EffectiveConfig) -> bool:
    if not snapshot.get("has_bid") or not snapshot.get("has_ask"):
        return False
    if float(snapshot.get("depth_top") or 0.0) <= 0.0:
        return False
    spread = snapshot.get("spread")
    if spread in (None, ""):
        return False
    return float(spread) <= float(config.max_spread if config.max_spread is not None else 0.10)


def _template_row(market: dict[str, Any], snapshot: dict[str, Any], score: float) -> dict[str, Any]:
    return {
        "_quality_score": score,
        "pm_market_id": market.get("market_id", ""),
        "pm_event_id": market.get("event_id", ""),
        "pm_slug": market.get("slug", ""),
        "pm_question": market.get("question", ""),
        "pm_market_type": market.get("market_type", ""),
        "pm_outcome": snapshot.get("outcome", ""),
        "pm_token_id": snapshot.get("token_id", ""),
        "pm_start_time": market.get("start_time", ""),
        "pm_end_time": market.get("end_time", ""),
        "pm_best_bid": snapshot.get("best_bid", ""),
        "pm_best_ask": snapshot.get("best_ask", ""),
        "pm_mid": snapshot.get("mid", ""),
        "pm_spread": snapshot.get("spread", ""),
        "pm_depth_top": snapshot.get("depth_top", ""),
        "pm_liquidity": market.get("liquidity", ""),
        "pm_volume_24h": market.get("volume_24h", ""),
        "pm_resolution_source": market.get("resolution_source", ""),
        "pm_description": market.get("description", ""),
        "pm_rules": market.get("rules", ""),
        "timestamp": "",
        "event_name": "",
        "home_team": "",
        "away_team": "",
        "start_time": "",
        "sport": "football",
        "league": market.get("league", ""),
        "external_market_type": "",
        "bookmaker": "",
        "external_outcome": "",
        "decimal_odds": "",
        "line": "",
        "handicap": "",
        "source": "",
        "notes": "",
        "manual_review_required": "TRUE",
        "suggested_reason": "Fill external odds manually; verify PM outcome/token correspondence before use.",
        "matching_notes": "",
    }


def _excluded_example(market: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "reason": reason,
        "market_id": market.get("market_id", ""),
        "sport": market.get("sport", ""),
        "market_type": market.get("market_type", ""),
        "market_type_confidence": market.get("market_type_confidence", ""),
        "liquidity": market.get("liquidity", ""),
        "volume_24h": market.get("volume_24h", ""),
        "question": market.get("question", ""),
    }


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
    columns = list(rows[0].keys())[:12]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows[:30]:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


__all__ = [
    "FOOTBALL_ODDS_TEMPLATE_COLUMNS",
    "build_football_odds_template_rows",
    "render_template_markdown",
    "save_football_odds_template",
]
