"""Market quality reports for real Polymarket read-only snapshots."""

from __future__ import annotations

import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import (
    NO_FOOTBALL_MARKETS_MESSAGE,
    filters_applied_from_config,
    profile_reports_dir,
    universe_profile_from_config,
)
from pm_sports.schemas import OrderBookSnapshot


def quoted_spread(snapshot: OrderBookSnapshot) -> float | None:
    if snapshot.best_bid is None or snapshot.best_ask is None:
        return None
    return snapshot.best_ask - snapshot.best_bid


def quality_score(market: dict[str, Any], snapshots: list[dict[str, Any]]) -> float:
    """Simple documented score: tight spread + bid/ask + depth + liquidity/volume.

    This is intentionally not optimized. It is a first-pass ranking metric for
    research triage, not a trading signal.
    """
    market_snaps = [snap for snap in snapshots if str(snap.get("market_id")) == str(market.get("market_id"))]
    if not market_snaps:
        return 0.0
    valid = [snap for snap in market_snaps if snap.get("has_bid") and snap.get("has_ask")]
    coverage = len(valid) / len(market_snaps) if market_snaps else 0.0
    spreads = [float(snap["spread_pct"]) for snap in valid if snap.get("spread_pct") is not None]
    avg_spread_pct = statistics.fmean(spreads) if spreads else 1.0
    depth = sum(float(snap.get("depth_top") or 0.0) for snap in market_snaps)
    liquidity = float(market.get("liquidity") or 0.0)
    volume = float(market.get("volume_24h") or 0.0)

    spread_component = max(0.0, 1.0 - min(avg_spread_pct, 1.0)) * 40.0
    coverage_component = coverage * 25.0
    depth_component = min(depth / 1_000.0, 1.0) * 15.0
    liquidity_component = min(liquidity / 10_000.0, 1.0) * 10.0
    volume_component = min(volume / 10_000.0, 1.0) * 10.0
    return round(spread_component + coverage_component + depth_component + liquidity_component + volume_component, 4)


def generate_market_quality_report(
    markets: list[dict[str, Any]],
    snapshots: list[dict[str, Any]],
    config: EffectiveConfig,
    *,
    market_meta: dict[str, Any] | None = None,
    orderbook_meta: dict[str, Any] | None = None,
    data_dir: str | Path = "data",
    football_only: bool | None = None,
    universe_profile: str | None = None,
) -> dict[str, Path]:
    profile = universe_profile or (market_meta or {}).get("universe_profile") or universe_profile_from_config(config)
    focus_football = bool(football_only if football_only is not None else profile == "football_only" or config.data_collection_football_only)
    report_markets = [market for market in markets if market.get("sport") == "football"] if focus_football else markets
    report_market_ids = {str(market.get("market_id", "")) for market in report_markets}
    report_snapshots = [snapshot for snapshot in snapshots if (not focus_football) or snapshot.get("sport") == "football" or str(snapshot.get("market_id", "")) in report_market_ids]
    rows = market_quality_rows(report_markets, report_snapshots)
    metrics = summary_metrics(report_markets, report_snapshots, config, rows, market_meta=market_meta, orderbook_meta=orderbook_meta)
    metrics["total_markets_downloaded"] = len(markets)
    metrics["football_markets_detected"] = sum(1 for market in markets if market.get("sport") == "football")
    metrics["football_report_focus"] = focus_football
    metrics["universe_profile"] = profile
    if focus_football and not report_markets:
        metrics["notices"] = [NO_FOOTBALL_MARKETS_MESSAGE]

    data_dir = Path(data_dir)
    reports_dir = profile_reports_dir(data_dir, profile if focus_football else profile)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = "football_market_quality" if focus_football else "market_quality"
    csv_path = reports_dir / f"{prefix}_{stamp}.csv"
    md_path = reports_dir / f"{prefix}_{stamp}.md"
    latest_md = reports_dir / f"{prefix}_latest.md"
    latest_csv = reports_dir / f"{prefix}_latest.csv"

    write_csv(csv_path, rows)
    write_csv(latest_csv, rows)
    markdown = render_markdown(metrics, rows)
    md_path.write_text(markdown, encoding="utf-8")
    latest_md.write_text(markdown, encoding="utf-8")
    run_meta = {
        "generated_at": metrics["generated_at"],
        "config_hash": metrics["config_hash"],
        "effective_config": metrics["effective_config"],
        "source_endpoints": metrics["source_endpoints"],
        "errors_by_type": metrics["errors_by_type"],
        "command": metrics.get("command", "market-quality"),
        "parameters": metrics.get("parameters", {}),
        "universe_profile": profile,
        "filters_applied": (market_meta or {}).get("filters_applied") or filters_applied_from_config(config),
    }
    csv_meta = write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta)
    md_meta = write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta)
    latest_csv_meta = write_artifact_metadata(latest_csv, row_count=len(rows), run_meta=run_meta)
    latest_md_meta = write_artifact_metadata(latest_md, row_count=len(rows), run_meta=run_meta)
    return {"markdown": md_path, "csv": csv_path, "latest_markdown": latest_md, "latest_csv": latest_csv, "csv_meta": csv_meta, "markdown_meta": md_meta, "latest_csv_meta": latest_csv_meta, "latest_markdown_meta": latest_md_meta}


def market_quality_rows(markets: list[dict[str, Any]], snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    snapshots_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for snapshot in snapshots:
        snapshots_by_market[str(snapshot.get("market_id", ""))].append(snapshot)
    rows: list[dict[str, Any]] = []
    for market in markets:
        market_id = str(market.get("market_id", ""))
        market_snaps = snapshots_by_market.get(market_id, [])
        spreads = [float(snap["spread_pct"]) for snap in market_snaps if snap.get("spread_pct") is not None]
        rows.append(
            {
                "market_id": market_id,
                "event_id": market.get("event_id", ""),
                "question": market.get("question", ""),
                "slug": market.get("slug", ""),
                "sport": market.get("sport", "unknown"),
                "league": market.get("league", "unknown"),
                "market_type": market.get("market_type", "unknown"),
                "enable_order_book": bool(market.get("enable_order_book")),
                "token_count": len(market.get("clobTokenIds") or []),
                "snapshots": len(market_snaps),
                "valid_books": sum(1 for snap in market_snaps if snap.get("has_bid") and snap.get("has_ask")),
                "avg_spread_pct": round(statistics.fmean(spreads), 6) if spreads else None,
                "max_spread_pct": round(max(spreads), 6) if spreads else None,
                "avg_depth_top": round(statistics.fmean([float(snap.get("depth_top") or 0.0) for snap in market_snaps]), 4) if market_snaps else 0.0,
                "liquidity": float(market.get("liquidity") or 0.0),
                "volume_24h": float(market.get("volume_24h") or 0.0),
                "quality_score": quality_score(market, snapshots),
            }
        )
    return sorted(rows, key=lambda row: row["quality_score"], reverse=True)


def summary_metrics(
    markets: list[dict[str, Any]],
    snapshots: list[dict[str, Any]],
    config: EffectiveConfig,
    rows: list[dict[str, Any]],
    *,
    market_meta: dict[str, Any] | None = None,
    orderbook_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spreads = [float(snapshot["spread"]) for snapshot in snapshots if snapshot.get("spread") is not None]
    spread_pcts = [float(snapshot["spread_pct"]) for snapshot in snapshots if snapshot.get("spread_pct") is not None]
    depths = [float(snapshot.get("depth_top") or 0.0) for snapshot in snapshots]
    parsing_issues = (market_meta or {}).get("parsing_issues", [])
    all_errors = list((market_meta or {}).get("errors", [])) + list((orderbook_meta or {}).get("errors", []))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_markets_downloaded": len(markets),
        "sports_markets": sum(1 for market in markets if market.get("sport") != "unknown"),
        "football_markets": sum(1 for market in markets if market.get("sport") == "football"),
        "enable_order_book_true": sum(1 for market in markets if market.get("enable_order_book")),
        "football_enable_order_book_true": sum(1 for market in markets if market.get("sport") == "football" and market.get("enable_order_book")),
        "markets_with_valid_clobTokenIds": sum(1 for market in markets if market.get("clobTokenIds")),
        "football_markets_with_valid_clobTokenIds": sum(1 for market in markets if market.get("sport") == "football" and market.get("clobTokenIds")),
        "tokens_queried": len(snapshots),
        "valid_books": sum(1 for snapshot in snapshots if snapshot.get("has_bid") and snapshot.get("has_ask")),
        "books_with_no_bid": sum(1 for snapshot in snapshots if not snapshot.get("has_bid")),
        "books_with_no_ask": sum(1 for snapshot in snapshots if not snapshot.get("has_ask")),
        "books_with_no_bid_or_ask": sum(1 for snapshot in snapshots if not (snapshot.get("has_bid") and snapshot.get("has_ask"))),
        "books_with_zero_depth": sum(1 for snapshot in snapshots if snapshot.get("zero_depth")),
        "orderbook_errors": len((orderbook_meta or {}).get("errors", [])),
        "avg_spread": round(statistics.fmean(spreads), 6) if spreads else None,
        "median_spread": round(statistics.median(spreads), 6) if spreads else None,
        "avg_spread_pct": round(statistics.fmean(spread_pcts), 6) if spread_pcts else None,
        "median_spread_pct": round(statistics.median(spread_pcts), 6) if spread_pcts else None,
        "avg_depth_top": round(statistics.fmean(depths), 4) if depths else 0.0,
        "market_type_distribution": dict(Counter(str(market.get("market_type", "unknown")) for market in markets)),
        "sport_market_type_distribution": dict(Counter(f"{market.get('sport', 'unknown')} x {market.get('market_type', 'unknown')}" for market in markets)),
        "parsing_issues": dict(Counter(parsing_issues)),
        "errors_by_type": dict(Counter(str(error.get("type", "unknown")) for error in all_errors if isinstance(error, dict))),
        "effective_config": config.to_dict(),
        "config_hash": config.config_hash,
        "top_football_markets": [row for row in rows if row.get("sport") == "football"][:30],
        "candidate_markets_for_research": candidate_market_rows([row for row in rows if row.get("sport") == "football"] or rows, config),
        "source_endpoints": ["stored market universe", "stored public CLOB /book snapshots"],
        "command": "market-quality",
        "parameters": {
            "football_only": config.data_collection_football_only,
            "universe_profile": universe_profile_from_config(config),
            "max_spread": config.max_spread,
            "min_liquidity": config.data_collection_min_liquidity,
            "min_volume_24h": config.data_collection_min_volume_24h,
        },
        "top_30": rows[:30],
        "worst_30_by_spread": sorted(
            [row for row in rows if row.get("max_spread_pct") is not None],
            key=lambda row: float(row.get("max_spread_pct") or 0.0),
            reverse=True,
        )[:30],
        "examples_unknown_markets": [row for row in rows if row.get("market_type") == "unknown"][:10],
        "notices": [],
    }


def render_markdown(metrics: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    title = "Polymarket football market quality report" if metrics.get("football_report_focus") else "Polymarket market quality report"
    lines = [
        f"# {title}",
        "",
        f"generated_at: `{metrics['generated_at']}`",
        f"config_hash: `{metrics['config_hash']}`",
        f"universe_profile: `{metrics.get('universe_profile', 'sports_all')}`",
        "",
        "## Summary",
        f"- total markets downloaded: {metrics['total_markets_downloaded']}",
        f"- football markets detected: {metrics.get('football_markets_detected', metrics.get('football_markets'))}",
        f"- sports markets: {metrics['sports_markets']}",
        f"- football markets: {metrics['football_markets']}",
        f"- enableOrderBook true: {metrics['enable_order_book_true']}",
        f"- football enableOrderBook true: {metrics['football_enable_order_book_true']}",
        f"- markets with valid clobTokenIds: {metrics['markets_with_valid_clobTokenIds']}",
        f"- football markets with valid clobTokenIds: {metrics['football_markets_with_valid_clobTokenIds']}",
        f"- tokens queried: {metrics['tokens_queried']}",
        f"- valid books: {metrics['valid_books']}",
        f"- books with no bid: {metrics['books_with_no_bid']}",
        f"- books with no ask: {metrics['books_with_no_ask']}",
        f"- books with no bid/ask: {metrics['books_with_no_bid_or_ask']}",
        f"- books with zero depth: {metrics['books_with_zero_depth']}",
        f"- orderbook errors: {metrics['orderbook_errors']}",
        f"- avg spread: {metrics['avg_spread']}",
        f"- median spread: {metrics['median_spread']}",
        f"- avg depth_top: {metrics['avg_depth_top']}",
        "",
    ]
    if metrics.get("notices"):
        lines.extend(["## Notices", *[f"- {notice}" for notice in metrics["notices"]], ""])
    lines.extend(
        [
            "## Quality score definition",
            "Simple 0-100 score: tighter spread (40 pts), bid/ask coverage (25), visible top depth (15), liquidity (10), and 24h volume (10). It is a research triage metric, NOT a trading signal.",
            "",
            "## Market type distribution",
        ]
    )
    lines.extend(f"- {name}: {count}" for name, count in metrics["market_type_distribution"].items())
    lines.extend(["", "## Sport x market_type distribution"])
    lines.extend(f"- {name}: {count}" for name, count in metrics["sport_market_type_distribution"].items())
    if metrics["top_football_markets"]:
        lines.extend(["", "## Top football markets", markdown_table(metrics["top_football_markets"])])
    lines.extend(["", "## Top football candidate markets", "Candidate criteria: spread present and within configured max_spread, bid/ask present, depth_top > 0, and positive volume/liquidity. Still NOT a trading signal.", markdown_table(metrics["candidate_markets_for_research"])])
    lines.extend(["", "## Top 30 markets by quality", markdown_table(metrics["top_30"])])
    lines.extend(["", "## Worst 30 markets by spread", markdown_table(metrics["worst_30_by_spread"])])
    lines.extend(["", "## Examples unknown markets", markdown_table(metrics["examples_unknown_markets"])])
    lines.extend(["", "## Parsing issues"])
    lines.extend([f"- {name}: {count}" for name, count in metrics["parsing_issues"].items()] or ["- none"])
    lines.extend(["", "## Errors by type"])
    lines.extend([f"- {name}: {count}" for name, count in metrics["errors_by_type"].items()] or ["- none"])
    lines.extend(["", "## Effective config", "```json", json.dumps(metrics["effective_config"], indent=2, sort_keys=True, default=str), "```", ""])
    return "\n".join(lines)


def candidate_market_rows(rows: list[dict[str, Any]], config: EffectiveConfig) -> list[dict[str, Any]]:
    max_spread = config.max_spread if config.max_spread is not None else 0.25
    candidates = [
        row
        for row in rows
        if row.get("avg_spread_pct") is not None
        and float(row.get("avg_spread_pct") or 0.0) <= max_spread
        and int(row.get("valid_books") or 0) > 0
        and float(row.get("avg_depth_top") or 0.0) > 0.0
        and float(row.get("liquidity") or 0.0) > 0.0
        and float(row.get("volume_24h") or 0.0) > 0.0
    ]
    return sorted(candidates, key=lambda row: (float(row.get("quality_score") or 0.0), float(row.get("volume_24h") or 0.0), float(row.get("liquidity") or 0.0)), reverse=True)[:30]


def markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No rows._"
    columns = ["quality_score", "market_id", "sport", "market_type", "valid_books", "avg_spread_pct", "avg_depth_top", "liquidity", "volume_24h", "question"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        values = [str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns]
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = sorted({key for row in rows for key in row})
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


__all__ = ["candidate_market_rows", "generate_market_quality_report", "market_quality_rows", "quality_score", "quoted_spread", "summary_metrics"]
