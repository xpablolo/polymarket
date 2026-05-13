"""Manual esports odds CSV fallback template. Research-only; no provider calls."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.research.esports.esports_market_parsing import subtype_supported
from pm_sports.research.esports.esports_reports import esports_reports_dir, utc_stamp, write_csv, write_json

PM_COLUMNS = ["pm_market_id", "pm_event_id", "pm_slug", "pm_question", "pm_game_title", "pm_market_type", "pm_market_subtype", "pm_outcome", "pm_map_number", "pm_line", "pm_handicap", "pm_token_id", "pm_start_time", "pm_end_time", "pm_best_bid", "pm_best_ask", "pm_mid", "pm_spread", "pm_depth_top", "pm_liquidity", "pm_volume_24h", "pm_description", "pm_rules"]
MANUAL_COLUMNS = ["timestamp", "provider", "event_name", "game_title", "team_a", "team_b", "start_time", "league", "tournament", "external_market_type", "external_market_subtype", "external_outcome", "decimal_odds", "line", "handicap", "map_number", "source", "notes"]
TEMPLATE_COLUMNS = PM_COLUMNS + MANUAL_COLUMNS


def build_esports_odds_template_rows(markets: list[dict[str, Any]], orderbooks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    books_by_token = {str(row.get("token_id")): row for row in orderbooks if row.get("token_id")}
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for market in markets:
        subtype = str(market.get("market_subtype") or "unknown")
        if not subtype_supported(subtype):
            skipped.append({"market_id": market.get("market_id"), "question": market.get("question"), "market_subtype": subtype, "reason": "UNSUPPORTED_SUBTYPE"})
            continue
        tokens = _as_list(market.get("clobTokenIds") or market.get("clob_token_ids"))
        outcomes = _as_list(market.get("outcomes"))
        for idx, token_id in enumerate(tokens):
            outcome = str(outcomes[idx]) if idx < len(outcomes) else ""
            book = books_by_token.get(str(token_id), {})
            rows.append({
                "pm_market_id": market.get("market_id", ""),
                "pm_event_id": market.get("event_id", ""),
                "pm_slug": market.get("slug", ""),
                "pm_question": market.get("question", ""),
                "pm_game_title": market.get("game_title", "unknown"),
                "pm_market_type": market.get("market_type", "esports"),
                "pm_market_subtype": subtype,
                "pm_outcome": outcome,
                "pm_map_number": market.get("map_number", ""),
                "pm_line": market.get("line") or market.get("pm_line") or "",
                "pm_handicap": market.get("handicap") or market.get("pm_handicap") or "",
                "pm_token_id": token_id,
                "pm_start_time": market.get("start_time", ""),
                "pm_end_time": market.get("end_time", ""),
                "pm_best_bid": book.get("best_bid", ""),
                "pm_best_ask": book.get("best_ask", ""),
                "pm_mid": book.get("mid", ""),
                "pm_spread": book.get("spread", ""),
                "pm_depth_top": book.get("depth_top", ""),
                "pm_liquidity": market.get("liquidity", ""),
                "pm_volume_24h": market.get("volume_24h", ""),
                "pm_description": market.get("description", ""),
                "pm_rules": market.get("rules", ""),
                "timestamp": "", "provider": "", "event_name": "", "game_title": market.get("game_title", ""), "team_a": market.get("team_a", ""), "team_b": market.get("team_b", ""), "start_time": market.get("start_time", ""), "league": market.get("esport_league", ""), "tournament": market.get("tournament", ""), "external_market_type": "", "external_market_subtype": subtype, "external_outcome": "", "decimal_odds": "", "line": market.get("line") or market.get("pm_line") or "", "handicap": market.get("handicap") or market.get("pm_handicap") or "", "map_number": market.get("map_number", ""), "source": "manual_csv", "notes": "",
            })
    return rows, skipped


def save_esports_odds_template(*, rows: list[dict[str, Any]], skipped: list[dict[str, Any]], config: EffectiveConfig, output: str | Path | None, metrics_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    stamp = utc_stamp()
    output_path = Path(output) if output else config.resolved_data_dir() / "manual_odds" / f"esports_odds_template_{stamp}.csv"
    write_csv(output_path, rows, TEMPLATE_COLUMNS)
    report_dir = esports_reports_dir(config.resolved_data_dir())
    report_md = report_dir / f"esports_odds_template_{stamp}.md"
    report_meta = report_dir / f"esports_odds_template_{stamp}.meta.json"
    metrics = {"template_rows": len(rows), "unsupported_skipped": len(skipped), **(metrics_extra or {})}
    report_md.write_text("\n".join(["# Esports manual odds template", *[f"{k}: `{v}`" for k, v in metrics.items()], "", "Warnings: unsupported subtypes skipped; no fair value exists until manual/provider odds are filled and validated.", "Safety: CSV generation only; no provider calls, no trading/orders/wallet/auth."]), encoding="utf-8")
    write_json(report_meta, {"metrics": metrics, "output": str(output_path), "skipped": skipped[:200], "columns": TEMPLATE_COLUMNS})
    return {"rows": rows, "skipped": skipped, "metrics": metrics, "paths": {"csv": output_path, "md": report_md, "meta": report_meta}}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else [parsed]
        except Exception:
            return [value] if value else []
    return [] if value in (None, "") else [value]
