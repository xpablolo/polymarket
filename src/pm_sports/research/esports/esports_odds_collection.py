"""Read-only esports odds collection and normalization for The Odds API."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.clients.the_odds_api_client import TheOddsAPIClient
from pm_sports.config import EffectiveConfig
from pm_sports.research.football_odds_provider_collection import apply_bookmaker_selection
from pm_sports.research.esports.esports_market_parsing import infer_game_title, provider_subtype
from pm_sports.research.esports.esports_provider_discovery import discover_esports_sports
from pm_sports.research.esports.esports_reports import markdown_table, write_report_bundle

ESPORTS_ODDS_COLUMNS = ["timestamp", "event_name", "home_team", "away_team", "start_time", "sport", "game_title", "league", "market_type", "market_subtype", "bookmaker", "outcome", "decimal_odds", "line", "handicap", "map_number", "source", "provider", "sport_key", "provider_event_id", "bookmaker_key", "provider_market_key", "validation_status", "warning", "raw_json", "external_group_id", "devig_prob_by_bookmaker", "bookmaker_overround", "valid_market_group"]


def collect_esports_odds(
    *,
    provider: str,
    sport_keys: list[str] | str,
    regions: str,
    markets: str,
    odds_format: str,
    bookmaker_selection_mode: str,
    config: EffectiveConfig,
    mock: bool = False,
    mock_fixture_path: str | Path | None = None,
) -> dict[str, Any]:
    if provider != "the_odds_api":
        raise ValueError(f"unsupported provider: {provider}")
    keys = resolve_sport_keys(sport_keys, provider=provider, config=config, mock=mock)
    all_rows: list[dict[str, Any]] = []
    raw_by_key: dict[str, Any] = {}
    statuses: list[dict[str, Any]] = []
    client = TheOddsAPIClient(mock=mock, timeout=config.data_collection_request_timeout_seconds, mock_fixture_path=mock_fixture_path or "data/examples/the_odds_api_esports_sports_mock.json")
    for key in keys:
        try:
            raw = client.get_odds(sport_key=key, regions=regions, markets=markets, odds_format=odds_format, bookmakers=None)
            rows, warnings = normalize_esports_odds(raw, sport_key=key)
            selection = apply_bookmaker_selection(rows, mode=bookmaker_selection_mode or config.odds_provider_default_bookmaker_selection_mode, bookmakers=None, bookmaker_priority=config.odds_provider_bookmaker_priority, max_bookmakers_per_event=config.odds_provider_max_bookmakers_per_event)
            selected = validate_esports_odds_groups(selection["rows"])
            all_rows.extend(selected)
            raw_by_key[key] = raw
            statuses.append({"sport_key": key, "status": "OK" if selected else "NO_EVENTS", "rows": len(selected), "events": len({r.get('provider_event_id') for r in selected}), "warnings": len(warnings), "rate_limit_remaining": (client.last_response_headers_safe or {}).get("x-requests-remaining", "")})
        except Exception as exc:
            statuses.append({"sport_key": key, "status": "API_ERROR", "rows": 0, "events": 0, "warnings": 1, "error": f"{type(exc).__name__}: {exc}"})
    metrics = {"sport_keys_requested": len(keys), "rows": len(all_rows), "events": len({r.get('provider_event_id') for r in all_rows}), "valid_groups": len({r.get('external_group_id') for r in all_rows if r.get('valid_market_group')}), "status_counts": _counts(statuses, "status")}
    md = "\n".join(["# Collect esports odds (read-only)", *[f"{k}: `{v}`" for k, v in metrics.items()], "", "## Statuses", markdown_table(statuses, ["sport_key", "status", "rows", "events", "warnings", "error"]), "", "## Sample", markdown_table(all_rows[:30], ["sport_key", "event_name", "market_subtype", "bookmaker", "outcome", "decimal_odds", "line", "warning"]), "", "Safety: The Odds API read-only; no Polymarket auth, no keys saved, no orders/broker."])
    paths = write_report_bundle(prefix="the_odds_api_esports_odds", rows=all_rows, markdown=md, raw_payload=raw_by_key, config=config, parameters={"provider": provider, "sport_keys": keys, "regions": regions, "markets": markets, "odds_format": odds_format, "bookmaker_selection_mode": bookmaker_selection_mode, "mock": mock, "provider_mode": "mock" if mock else "real", "source_endpoints": ["The Odds API v4 /sports/{sport}/odds read-only"], "response_headers_safe": client.last_response_headers_safe}, metrics=metrics, processed_latest_name="the_odds_api_esports_odds_latest.csv")
    return {"rows": all_rows, "raw": raw_by_key, "statuses": statuses, "metrics": metrics, "paths": paths}


def resolve_sport_keys(sport_keys: list[str] | str, *, provider: str, config: EffectiveConfig, mock: bool) -> list[str]:
    if isinstance(sport_keys, str):
        if sport_keys.strip().lower() == "auto":
            discovery = discover_esports_sports(provider=provider, config=config, mock=mock)
            return [row["key"] for row in discovery["rows"] if row.get("active") is not False]
        return [part.strip() for part in sport_keys.split(",") if part.strip()]
    return [str(item).strip() for item in sport_keys if str(item).strip()]


def normalize_esports_odds(raw: Any, *, sport_key: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    events = raw if isinstance(raw, list) else []
    rows: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()
    for event in events:
        if not isinstance(event, dict):
            continue
        home = str(event.get("home_team") or "").strip()
        away = str(event.get("away_team") or "").strip()
        event_name = f"{home} vs {away}".strip(" vs") or str(event.get("id") or "")
        game_title = infer_game_title(sport_key, event.get("sport_title"), event_name)
        for bookmaker in event.get("bookmakers") or []:
            if not isinstance(bookmaker, dict):
                continue
            for market in bookmaker.get("markets") or []:
                key = str((market or {}).get("key") or "")
                subtype, market_warning = provider_subtype(key)
                for outcome in (market or {}).get("outcomes") or []:
                    if not isinstance(outcome, dict):
                        continue
                    price = _float(outcome.get("price"))
                    if price is None or price <= 1:
                        warnings.append({"code": "INVALID_ODDS", "event_id": event.get("id"), "market": key})
                        continue
                    point = outcome.get("point")
                    line = _line(point) if key in {"totals", "spreads"} and point not in (None, "") else ""
                    subtype, warning = provider_subtype(key, outcome=str(outcome.get("name") or ""), point=point)
                    rows.append({"timestamp": str(market.get("last_update") or bookmaker.get("last_update") or now), "event_name": event_name, "home_team": home, "away_team": away, "start_time": str(event.get("commence_time") or ""), "sport": "esports", "game_title": game_title, "league": str(event.get("sport_title") or sport_key), "market_type": key, "market_subtype": subtype, "bookmaker": str(bookmaker.get("title") or bookmaker.get("key") or ""), "outcome": str(outcome.get("name") or ""), "decimal_odds": price, "line": line, "handicap": line if key == "spreads" else "", "map_number": "", "source": "the_odds_api", "provider": "the_odds_api", "sport_key": sport_key, "provider_event_id": str(event.get("id") or ""), "bookmaker_key": str(bookmaker.get("key") or ""), "provider_market_key": key, "validation_status": "PENDING", "warning": warning or market_warning, "raw_json": json.dumps({"event_id": event.get("id"), "bookmaker": bookmaker.get("key"), "market": key, "outcome": outcome}, sort_keys=True, default=str)})
    return rows, warnings


def validate_esports_odds_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = (str(row.get("provider_event_id")), str(row.get("bookmaker_key") or row.get("bookmaker")), str(row.get("market_subtype")), str(row.get("line")), str(row.get("map_number")), str(row.get("provider_market_key")))
        groups[key].append(row)
    out: list[dict[str, Any]] = []
    for index, (_, group_rows) in enumerate(groups.items(), start=1):
        probs = [1.0 / float(row["decimal_odds"]) for row in group_rows if _float(row.get("decimal_odds"))]
        overround = sum(probs) - 1.0 if probs else ""
        valid = len(group_rows) >= 2 and all(not row.get("warning") for row in group_rows)
        for row, prob in zip(group_rows, probs or [""] * len(group_rows)):
            item = dict(row)
            item["external_group_id"] = f"esports-ext-{index}"
            item["devig_prob_by_bookmaker"] = (prob / sum(probs)) if probs and sum(probs) > 0 else ""
            item["bookmaker_overround"] = overround
            item["valid_market_group"] = valid
            item["validation_status"] = "VALID" if valid else "INVALID_OR_AMBIGUOUS"
            out.append(item)
    return out


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _line(value: Any) -> str:
    number = _float(value)
    if number is None:
        return ""
    return f"{number:.1f}" if number.is_integer() else f"{number:g}"


def _counts(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "")
        out[value] = out.get(value, 0) + 1
    return out
