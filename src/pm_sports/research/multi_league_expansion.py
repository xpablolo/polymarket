"""Multi-league football provider expansion, read-only research flows."""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.clients.odds_provider_base import MissingOddsAPIKeyError, OddsProviderError
from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy as CLOBRetryPolicy
from pm_sports.clients.polymarket_gamma import PolymarketGammaClient, RetryPolicy as GammaRetryPolicy
from pm_sports.clients.the_odds_api_client import TheOddsAPIClient
from pm_sports.config import EffectiveConfig
from pm_sports.config_secrets import is_secret_loaded, load_local_env_if_present
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import collect_market_universe, profile_reports_dir, save_market_universe
from pm_sports.data.orderbook_store import collect_orderbook_snapshots, save_orderbook_snapshots
from pm_sports.research.external_fair_value import build_external_fair_value_rows, fair_value_metrics, load_review_csv, save_external_fair_value_report
from pm_sports.research.football_matching import filter_pm_markets_for_provider_matching, load_team_aliases, match_polymarket_to_external, save_matching_report
from pm_sports.research.football_odds_provider_collection import collect_football_odds
from pm_sports.research.football_odds_validation import validate_football_odds_csv
from pm_sports.research.lifecycle_token_selection import select_lifecycle_tokens
from pm_sports.research.polymarket_ws_stream import run_polymarket_ws_stream
from pm_sports.research.provider_real_lifecycle import apply_final_previews, build_book_freshness, paper_preview_summary, safety_flags, staleness_metrics

DEFAULT_FOOTBALL_SPORT_KEYS = [
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_germany_bundesliga",
    "soccer_italy_serie_a",
    "soccer_france_ligue_one",
    "soccer_uefa_champs_league",
    "soccer_uefa_europa_league",
    "soccer_usa_mls",
]
SPORTS_COLUMNS = ["key", "group", "title", "description", "active", "has_outrights"]


def list_odds_sports(*, provider: str, filter_text: str, mock: bool, config: EffectiveConfig, data_dir: Path | None = None) -> dict[str, Any]:
    if provider != "the_odds_api":
        raise ValueError(f"unsupported provider: {provider}")
    load_local_env_if_present(Path.cwd())
    client = TheOddsAPIClient(mock=mock, timeout=config.data_collection_request_timeout_seconds)
    raw = client.get_sports()
    rows = [row for row in raw if _sport_filter(row, filter_text)]
    paths = save_sports_list(raw, rows, config, data_dir or config.resolved_data_dir(), parameters={"provider": provider, "filter": filter_text, "mock": mock, "provider_mode": "mock" if mock else "real", "response_status_code": client.last_response_status_code, "response_headers_safe": client.last_response_headers_safe})
    return {"raw": raw, "rows": rows, "paths": paths, "metrics": {"sports_total": len(raw), "sports_filtered": len(rows), "active_filtered": sum(1 for row in rows if bool(row.get("active"))), "rate_limit_remaining": _rate_remaining(client.last_response_headers_safe)}}


def collect_football_odds_multi(
    *,
    provider: str,
    sport_keys: list[str],
    regions: str,
    markets: str,
    odds_format: str,
    bookmaker_selection_mode: str,
    mock: bool,
    config: EffectiveConfig,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    data_dir = data_dir or config.resolved_data_dir()
    load_local_env_if_present(Path.cwd())
    all_rows: list[dict[str, Any]] = []
    raw_by_key: dict[str, Any] = {}
    statuses: list[dict[str, Any]] = []
    fatal_errors = {"AUTH_ERROR", "RATE_LIMIT"}
    for sport_key in sport_keys:
        try:
            result = collect_football_odds(provider=provider, sport_key=sport_key, regions=regions, markets=markets, odds_format=odds_format, bookmakers=None, mock=mock, config=config, bookmaker_selection_mode=bookmaker_selection_mode, command="collect-football-odds-multi", validate=False)
            rows = [dict(row, sport_key=sport_key, competition=row.get("league") or row.get("sport") or sport_key, provider_league=row.get("league") or sport_key) for row in result.get("rows") or []]
            all_rows.extend(rows)
            raw_by_key[sport_key] = result.get("raw")
            statuses.append(_sport_status(sport_key, "OK" if rows else "NO_EVENTS", rows, result.get("provider_metadata") or {}, warnings=result.get("warnings") or []))
        except MissingOddsAPIKeyError:
            raise
        except Exception as exc:
            status = "RATE_LIMIT" if "429" in str(exc) else ("AUTH_ERROR" if "401" in str(exc) or "403" in str(exc) else "API_ERROR")
            statuses.append({"sport_key": sport_key, "status": status, "error": f"{type(exc).__name__}: {exc}", "rows": 0, "events": 0, "groups": 0, "valid_groups": 0, "warnings": 0, "rate_limit_remaining": ""})
            if status in fatal_errors:
                break
    pre_filter_count = len(all_rows)
    all_rows, filtered_overround_groups = _filter_overround_groups(all_rows, float(getattr(config, "odds_provider_max_overround", 0.08)))
    paths = save_multi_odds(raw_by_key, all_rows, statuses, config, data_dir, parameters={"provider": provider, "sport_keys": sport_keys, "regions": regions, "markets": markets, "odds_format": odds_format, "bookmaker_selection_mode": bookmaker_selection_mode, "mock": mock, "provider_mode": "mock" if mock else "real", "pre_filter_rows": pre_filter_count, "filtered_overround_groups": filtered_overround_groups})
    validated_rows, validation_summary, validation_paths = validate_football_odds_csv(paths["latest_csv"], config, data_dir, command="collect-football-odds-multi", parameters={"odds_csv": str(paths["latest_csv"]), "sport_keys": sport_keys, "provider": provider, "mock": mock})
    metrics = multi_collect_metrics(all_rows, statuses, validation_summary)
    metrics["pre_filter_rows"] = pre_filter_count
    metrics["filtered_overround_groups"] = len(filtered_overround_groups)
    metrics["filtered_overround_rows"] = pre_filter_count - len(all_rows)
    return {"rows": all_rows, "statuses": statuses, "paths": paths, "validation": {"rows": validated_rows, "summary": validation_summary, "paths": validation_paths}, "metrics": metrics}


def run_provider_real_lifecycle_multi(config: EffectiveConfig, args: dict[str, Any]) -> dict[str, Any]:
    if not bool(args.get("dry_run", True)):
        raise ValueError("provider-real-lifecycle-multi is read-only metadata only; --dry-run must remain true")
    data_dir = config.resolved_data_dir()
    load_local_env_if_present(Path.cwd())
    run_config = replace(config, data_collection_universe_profile="football_only", data_collection_football_only=True, data_collection_sports_only=True, data_collection_market_limit=int(args.get("market_limit") or config.data_collection_market_limit), data_collection_clob_snapshot_limit=int(args.get("orderbook_limit") or config.data_collection_clob_snapshot_limit))
    sport_keys = _split_csv(args.get("sport_keys")) or getattr(config, "odds_provider_football_sport_keys", DEFAULT_FOOTBALL_SPORT_KEYS)

    gamma = PolymarketGammaClient(run_config.gamma_base_url, timeout=run_config.data_collection_request_timeout_seconds, retry_policy=GammaRetryPolicy(run_config.data_collection_max_retries, run_config.data_collection_retry_backoff_seconds))
    markets, market_meta = collect_market_universe(gamma, run_config)
    market_paths = save_market_universe(markets, {**market_meta, "command": "provider-real-lifecycle-multi", "parameters": _safe_args(args)}, data_dir)
    clob = CLOBReadOnlyClient(run_config.clob_base_url, timeout=run_config.data_collection_request_timeout_seconds, retry_policy=CLOBRetryPolicy(run_config.data_collection_max_retries, run_config.data_collection_retry_backoff_seconds))
    orderbooks, orderbook_meta = collect_orderbook_snapshots(clob, markets, run_config, limit=int(args.get("orderbook_limit") or run_config.data_collection_clob_snapshot_limit))
    orderbook_paths = save_orderbook_snapshots(orderbooks, {**orderbook_meta, "command": "provider-real-lifecycle-multi", "parameters": _safe_args(args)}, data_dir)

    collect_result = collect_football_odds_multi(provider=str(args.get("provider") or "the_odds_api"), sport_keys=sport_keys, regions=str(args.get("regions") or getattr(config, "odds_provider_multi_league_regions", "uk,eu")), markets=str(args.get("markets") or getattr(config, "odds_provider_multi_league_markets", "h2h,totals")), odds_format=str(args.get("odds_format") or getattr(config, "odds_provider_multi_league_odds_format", "decimal")), bookmaker_selection_mode=str(args.get("bookmaker_selection_mode") or getattr(config, "odds_provider_multi_league_bookmaker_selection_mode", "priority")), mock=bool(args.get("mock_provider", False)), config=run_config, data_dir=data_dir)
    validation = collect_result.get("validation") or {}
    validation_summary = validation.get("summary") or {}
    if not validation_summary.get("valid"):
        metrics = {**collect_result["metrics"], "pm_markets": len(markets), "pm_orderbooks": len(orderbooks), "stopped_before_matching": True}
        paths = save_multi_league_report([], metrics, collect_result, {}, {}, run_config, data_dir, parameters=_safe_args(args), path_groups={"multi_collect": collect_result.get("paths") or {}, "validation": validation.get("paths") or {}, "markets": market_paths, "orderbooks": orderbook_paths})
        return {"metrics": metrics, "paths": paths, "collect": collect_result, "fair_rows": [], "preview_rows": [], "ws_result": {}, "errors": ["MULTI_VALIDATION_INVALID"]}

    external_rows = validation.get("rows") or collect_result.get("rows") or []
    aliases = load_team_aliases()
    filter_result = filter_pm_markets_for_provider_matching(markets, orderbooks, run_config)
    clean_markets = filter_result["supported_markets"]
    match_result = match_polymarket_to_external(clean_markets, external_rows, aliases=aliases)
    match_result["pm_universe_filter_summary"] = filter_result["summary"]
    match_paths = save_matching_report(match_result, run_config, data_dir, universe_profile="football_only", command="provider-real-lifecycle-multi", parameters=_safe_args(args), external_rows_count=len(external_rows), polymarket_markets_count=len(clean_markets))
    review_rows = load_review_csv(args.get("review_csv"))
    fair_rows, match_result = build_external_fair_value_rows(clean_markets, orderbooks, external_rows, run_config, match_result=match_result, aliases=aliases, review_rows=review_rows)
    fair_paths = save_external_fair_value_report(fair_rows, match_result, run_config, data_dir, universe_profile="football_only", command="provider-real-lifecycle-multi", parameters=_safe_args(args))
    fair_metrics = fair_value_metrics(fair_rows, match_result)

    selection = select_lifecycle_tokens(fair_value_rows=fair_rows, orderbooks=orderbooks, config=run_config, data_dir=str(data_dir), max_tokens=int(args.get("max_tokens") or 20), include_research_candidates=bool(args.get("include_research_candidates", False)), track_high_confidence=bool(args.get("track_high_confidence", True)), fallback_executable=bool(args.get("fallback_executable", False)))
    selected = selection.get("tokens") or []
    ws_result: dict[str, Any] = {}
    duration = float(args.get("ws_duration_seconds") or 0)
    if selected and duration > 0:
        ws_result = run_polymarket_ws_stream(selection_mode="explicit_tokens", token_ids=[row["token_id"] for row in selected], max_tokens=int(args.get("max_tokens") or 20), duration_seconds=duration, max_messages=args.get("ws_max_messages"), mock=False, config=run_config, enable_reconciliation=bool(args.get("enable_reconciliation", True)), reconciliation_interval_seconds=args.get("reconciliation_interval_seconds"), candidate_lifecycle=True, fair_value_csv=fair_paths.get("latest_processed_csv"), ready_csv=None, include_research_candidates=True, min_edge_net=args.get("min_edge_net"), max_spread=args.get("max_spread"), command="provider-real-lifecycle-multi-ws")
    freshness = build_book_freshness(ws_result=ws_result, collected_orderbooks=orderbooks, selected_tokens=selected, config=run_config) if ws_result else _freshness_from_orderbooks(selected, orderbooks, run_config)
    stale = staleness_metrics({"provider_metadata": {"request_timestamp": datetime.now(timezone.utc).isoformat()}}, orderbooks, fair_paths, run_config, ws_result=ws_result, ready_csv=None, book_freshness=freshness)
    preview_rows = apply_final_previews(selected, freshness, stale, run_config)
    preview_rows = _enrich_preview_rows_with_provider_context(preview_rows, external_rows)
    preview_summary = paper_preview_summary(preview_rows)
    lifecycle_rows = ws_result.get("lifecycle_rows") or []

    metrics = {**collect_result["metrics"], **fair_metrics, "raw_pm_markets": len(markets), "pm_markets": len(markets), "clean_pm_markets": len(clean_markets), "pm_orderbooks": len(orderbooks), "fair_value_rows": len(fair_rows), "high_confidence_matches": sum(1 for item in match_result.get("matched", []) if item.get("decision") == "MATCH_HIGH_CONFIDENCE"), "tokens_selected": len(selected), "selection_source_counts": _counts(preview_rows, "selection_source"), "lifecycle_mode_counts": _counts(preview_rows, "lifecycle_mode"), "paper_preview_counts": _counts(preview_rows, "paper_preview_reason"), "paper_preview_action_counts": _counts(preview_rows, "paper_preview_action"), "would_open_buy": preview_summary.get("would_open_buy", 0), "positive_net_edge_below_threshold": sum(1 for row in preview_rows if (_float(row.get("net_edge_after_fee")) or 0) > 0 and row.get("paper_preview_action") != "WOULD_OPEN_BUY"), "avg_net_edge_after_fee": preview_summary.get("avg_net_edge_after_fee"), "max_net_edge_after_fee": preview_summary.get("max_net_edge_after_fee"), "ws_skipped": duration <= 0, "ws_messages": (ws_result.get("metrics") or {}).get("messages_received", 0), "reconciliation_status_counts": _counts(ws_result.get("reconciliation_rows") or [], "reconciliation_status"), "stale_counts_by_type": stale.get("stale_counts_by_type"), "book_freshness_source_counts": stale.get("book_freshness_source_counts"), "opportunity_breakdown_by_sport_key": _opportunity_breakdown(preview_rows, "sport_key"), "opportunity_breakdown_by_market_type": _opportunity_breakdown(preview_rows, "external_market_type"), "opportunity_breakdown_by_bookmaker": _opportunity_breakdown(preview_rows, "bookmaker")}
    paths = save_multi_league_report(preview_rows, metrics, collect_result, match_result, fair_metrics, run_config, data_dir, parameters=_safe_args(args), path_groups={"multi_collect": collect_result.get("paths") or {}, "validation": validation.get("paths") or {}, "markets": market_paths, "orderbooks": orderbook_paths, "matching": match_paths, "fair_value": fair_paths, "ws": ws_result.get("paths") or {}})
    return {"metrics": metrics, "paths": paths, "collect": collect_result, "fair_rows": fair_rows, "preview_rows": preview_rows, "ws_result": ws_result, "errors": []}


def save_sports_list(raw: list[dict[str, Any]], rows: list[dict[str, Any]], config: EffectiveConfig, data_dir: Path, *, parameters: dict[str, Any]) -> dict[str, Path]:
    stamp = _stamp()
    reports = profile_reports_dir(data_dir, "football_only")
    raw_dir = data_dir / "raw" / "external_odds" / "the_odds_api"
    reports.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_json = raw_dir / f"sports_{stamp}.json"
    csv_path = reports / f"the_odds_api_sports_{stamp}.csv"
    md_path = reports / f"the_odds_api_sports_{stamp}.md"
    meta_path = reports / f"the_odds_api_sports_{stamp}.meta.json"
    raw_json.write_text(json.dumps(raw, indent=2, sort_keys=True, default=str), encoding="utf-8")
    _write_csv(csv_path, rows, SPORTS_COLUMNS)
    md_path.write_text("\n".join(["# The Odds API sports", "", *[f"- {row.get('key')}: {row.get('title')} active={row.get('active')} outrights={row.get('has_outrights')}" for row in rows]]), encoding="utf-8")
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(), "config_hash": config.config_hash, "parameters": _safe_args(parameters), "metrics": {"raw_sports": len(raw), "filtered_sports": len(rows)}, "paths": {"raw_json": str(raw_json), "csv": str(csv_path), "markdown": str(md_path)}, "safety_flags": safety_flags(config)}
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    run_meta = {"generated_at": meta["generated_at"], "config_hash": config.config_hash, "effective_config": config.to_dict(), "command": "list-odds-sports", "parameters": meta["parameters"], "source_endpoints": ["The Odds API /v4/sports read-only"], "errors": [], "safety_flags": safety_flags(config)}
    return {"raw_json": raw_json, "csv": csv_path, "markdown": md_path, "meta_json": meta_path, "csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta), "markdown_meta": write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta)}


def save_multi_odds(raw_by_key: dict[str, Any], rows: list[dict[str, Any]], statuses: list[dict[str, Any]], config: EffectiveConfig, data_dir: Path, *, parameters: dict[str, Any]) -> dict[str, Path]:
    stamp = _stamp()
    raw_dir = data_dir / "raw" / "external_odds" / "the_odds_api"
    processed = data_dir / "processed" / "external_odds"
    reports = profile_reports_dir(data_dir, "football_only")
    raw_dir.mkdir(parents=True, exist_ok=True); processed.mkdir(parents=True, exist_ok=True); reports.mkdir(parents=True, exist_ok=True)
    for sport_key, raw in raw_by_key.items():
        (raw_dir / f"odds_{sport_key}_{stamp}.json").write_text(json.dumps(raw, indent=2, sort_keys=True, default=str), encoding="utf-8")
    csv_path = processed / f"the_odds_api_football_multi_odds_{stamp}.csv"
    latest_csv = processed / "the_odds_api_football_multi_odds_latest.csv"
    report_csv = reports / f"the_odds_api_football_multi_odds_{stamp}.csv"
    report_md = reports / f"the_odds_api_football_multi_odds_{stamp}.md"
    meta_path = reports / f"the_odds_api_football_multi_odds_{stamp}.meta.json"
    columns = _multi_columns(rows)
    _write_csv(csv_path, rows, columns); shutil.copyfile(csv_path, latest_csv); _write_csv(report_csv, rows, columns)
    metrics = multi_collect_metrics(rows, statuses, {})
    report_md.write_text(render_multi_collect_markdown(metrics, statuses), encoding="utf-8")
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(), "config_hash": config.config_hash, "parameters": _safe_args(parameters), "metrics": metrics, "sport_key_statuses": statuses, "paths": {"processed_csv": str(csv_path), "latest_csv": str(latest_csv), "report_csv": str(report_csv), "report_markdown": str(report_md)}, "safety_flags": safety_flags(config)}
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    run_meta = {"generated_at": meta["generated_at"], "config_hash": config.config_hash, "effective_config": config.to_dict(), "command": "collect-football-odds-multi", "parameters": meta["parameters"], "source_endpoints": ["The Odds API odds read-only"], "errors": [s for s in statuses if s.get("status") not in {"OK", "NO_EVENTS"}], "safety_flags": safety_flags(config)}
    return {"processed_csv": csv_path, "latest_csv": latest_csv, "report_csv": report_csv, "report_markdown": report_md, "meta_json": meta_path, "processed_csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta), "latest_csv_meta": write_artifact_metadata(latest_csv, row_count=len(rows), run_meta=run_meta)}


def save_multi_league_report(preview_rows: list[dict[str, Any]], metrics: dict[str, Any], collect_result: dict[str, Any], match_result: dict[str, Any], fair_metrics: dict[str, Any], config: EffectiveConfig, data_dir: Path, *, parameters: dict[str, Any], path_groups: dict[str, dict[str, Any]]) -> dict[str, Path]:
    stamp = _stamp()
    reports = profile_reports_dir(data_dir, "football_only")
    reports.mkdir(parents=True, exist_ok=True)
    csv_path = reports / f"multi_league_universe_{stamp}.csv"
    md_path = reports / f"multi_league_universe_{stamp}.md"
    meta_path = reports / f"multi_league_universe_{stamp}.meta.json"
    latest_csv = reports / "multi_league_universe_latest.csv"
    latest_md = reports / "multi_league_universe_latest.md"
    latest_meta = reports / "multi_league_universe_latest.meta.json"
    rows = top_opportunity_rows(preview_rows, limit=50)
    _write_csv(csv_path, rows, list(dict.fromkeys([*(key for row in rows for key in row.keys())])) or ["empty"])
    shutil.copyfile(csv_path, latest_csv)
    md_path.write_text(render_multi_league_markdown(metrics, rows, collect_result), encoding="utf-8")
    shutil.copyfile(md_path, latest_md)
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(), "config_hash": config.config_hash, "parameters": _safe_args(parameters), "metrics": metrics, "sport_key_statuses": collect_result.get("statuses") or [], "paths": {k: {kk: str(vv) for kk, vv in (v or {}).items()} for k, v in path_groups.items()}, "safety_flags": safety_flags(config)}
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    shutil.copyfile(meta_path, latest_meta)
    run_meta = {"generated_at": meta["generated_at"], "config_hash": config.config_hash, "effective_config": config.to_dict(), "command": "provider-real-lifecycle-multi", "parameters": meta["parameters"], "source_endpoints": ["The Odds API read-only", "Gamma/CLOB public read-only"], "errors": [], "safety_flags": safety_flags(config)}
    return {"csv": csv_path, "markdown": md_path, "meta_json": meta_path, "latest_csv": latest_csv, "latest_markdown": latest_md, "latest_meta_json": latest_meta, "csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta), "markdown_meta": write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta)}


def top_opportunity_rows(rows: list[dict[str, Any]], *, limit: int = 50) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: (_float(row.get("net_edge_after_fee")) if _float(row.get("net_edge_after_fee")) is not None else -999), reverse=True)[:limit]


def multi_collect_metrics(rows: list[dict[str, Any]], statuses: list[dict[str, Any]], validation_summary: dict[str, Any]) -> dict[str, Any]:
    return {"requested_sport_keys": len(statuses), "successful_sport_keys": sum(1 for s in statuses if s.get("status") in {"OK", "NO_EVENTS"}), "failed_sport_keys": sum(1 for s in statuses if s.get("status") not in {"OK", "NO_EVENTS"}), "provider_rows": len(rows), "provider_events": len({r.get("provider_event_id") or r.get("event_id_external") or r.get("event_name") for r in rows}), "provider_groups": len({r.get("external_group_id") for r in rows if r.get("external_group_id")}), "valid_groups": validation_summary.get("valid_groups", len({r.get("external_group_id") for r in rows if r.get("external_group_id")})), "bookmakers": sorted({str(r.get("bookmaker_key") or r.get("bookmaker") or "") for r in rows if r.get("bookmaker") or r.get("bookmaker_key")}), "bookmakers_count": len({str(r.get("bookmaker_key") or r.get("bookmaker") or "") for r in rows if r.get("bookmaker") or r.get("bookmaker_key")}), "rows_by_sport_key": dict(Counter(str(r.get("sport_key") or r.get("sport") or "") for r in rows)), "events_by_sport_key": {s.get("sport_key"): s.get("events") for s in statuses}, "warning_counts": validation_summary.get("warning_counts", {}), "validation_valid": validation_summary.get("valid"), "rate_limit_remaining": next((s.get("rate_limit_remaining") for s in reversed(statuses) if s.get("rate_limit_remaining") not in (None, "")), "")}


def _sport_status(sport_key: str, status: str, rows: list[dict[str, Any]], meta: dict[str, Any], *, warnings: list[dict[str, Any]]) -> dict[str, Any]:
    return {"sport_key": sport_key, "status": status, "rows": len(rows), "events": len({r.get("provider_event_id") or r.get("event_name") for r in rows}), "groups": len({r.get("external_group_id") for r in rows if r.get("external_group_id")}), "valid_groups": len({r.get("external_group_id") for r in rows if r.get("external_group_id")}), "warnings": len(warnings), "rate_limit_remaining": _rate_remaining((meta or {}).get("response_headers_safe") or {})}


def render_multi_collect_markdown(metrics: dict[str, Any], statuses: list[dict[str, Any]]) -> str:
    return "\n".join(["# Multi-league football odds collection", "", *[f"- {k}: {v}" for k, v in metrics.items()], "", "## Sport key statuses", _md_table(statuses, ["sport_key", "status", "rows", "events", "groups", "valid_groups", "warnings", "rate_limit_remaining"]), "", "Safety: provider odds read-only; no trading/orders/wallet/auth Polymarket."])


def render_multi_league_markdown(metrics: dict[str, Any], rows: list[dict[str, Any]], collect_result: dict[str, Any]) -> str:
    language = "No trade-ready opportunities." if int(metrics.get("would_open_buy") or 0) == 0 else "Metadata-only WOULD_OPEN_BUY rows found; no execution performed."
    return "\n".join(["# Multi-league sports universe expansion", "", language, "", "## Summary", *[f"- {k}: {v}" for k, v in metrics.items()], "", "## Sport key statuses", _md_table(collect_result.get("statuses") or [], ["sport_key", "status", "rows", "events", "groups", "valid_groups", "rate_limit_remaining"]), "", "## Top opportunities", _md_table(rows[:50], ["sport_key", "provider_league", "external_market_type", "pm_market_subtype", "external_market_subtype", "question", "outcome", "selection_source", "lifecycle_mode", "bookmaker", "fair_prob", "best_ask", "gross_edge", "estimated_fee_per_share", "net_edge_after_fee", "paper_preview_action", "paper_preview_reason"]), "", "Safety: read-only provider odds + public PM market data only; no orders/wallet/auth/broker/paper execution."])


def _freshness_from_orderbooks(selected: list[dict[str, Any]], orderbooks: list[dict[str, Any]], config: EffectiveConfig) -> dict[str, dict[str, Any]]:
    now = datetime.now(timezone.utc)
    by_token = {str(row.get("token_id") or ""): row for row in orderbooks}
    out: dict[str, dict[str, Any]] = {}
    for row in selected:
        token = str(row.get("token_id") or "")
        book = by_token.get(token, {})
        out[token] = {"token_id": token, "book_freshness_source_used": "COLLECTED_ORDERBOOK" if book else "MISSING", "staleness_status": "FRESH" if book else "STALE_ORDERBOOK", "preview_book_best_bid": book.get("best_bid", ""), "preview_book_best_ask": book.get("best_ask", ""), "preview_book_depth_top": book.get("depth_top", ""), "preview_book_checked_at": book.get("timestamp", now.isoformat()), "preview_book_age_seconds": 0.0, "final_rest_status": "WS_SKIPPED"}
    return out


def _filter_overround_groups(rows: list[dict[str, Any]], max_overround: float) -> tuple[list[dict[str, Any]], list[str]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(row.get("external_group_id") or row.get("provider_event_id") or row.get("event_name") or len(groups))].append(row)
    keep: list[dict[str, Any]] = []
    filtered: list[str] = []
    for group_id, group_rows in groups.items():
        overround = next((_float(row.get("overround") or row.get("bookmaker_overround")) for row in group_rows if _float(row.get("overround") or row.get("bookmaker_overround")) is not None), None)
        if overround is None:
            probs = []
            for row in group_rows:
                odds = _float(row.get("decimal_odds"))
                if odds and odds > 1.0:
                    probs.append(1.0 / odds)
            overround = sum(probs) - 1.0 if probs else None
        if overround is not None and overround > max_overround:
            filtered.append(group_id)
            continue
        keep.extend(group_rows)
    return keep, filtered


def _enrich_preview_rows_with_provider_context(preview_rows: list[dict[str, Any]], external_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    index: dict[tuple[str, str, str], dict[str, Any]] = {}
    fallback: dict[tuple[str, str], dict[str, Any]] = {}
    for row in external_rows:
        event = _norm_key(row.get("event_name") or row.get("external_event_name"))
        bookmaker = _norm_key(row.get("bookmaker") or row.get("bookmaker_key"))
        outcome = _norm_key(row.get("outcome") or row.get("external_outcome"))
        if not event or not bookmaker:
            continue
        index.setdefault((event, bookmaker, outcome), row)
        fallback.setdefault((event, bookmaker), row)
    enriched: list[dict[str, Any]] = []
    for row in preview_rows:
        item = dict(row)
        event = _norm_key(item.get("external_event_name") or item.get("event_name"))
        bookmaker = _norm_key(item.get("bookmaker") or item.get("bookmaker_key"))
        outcome = _norm_key(item.get("external_outcome") or item.get("outcome"))
        source = index.get((event, bookmaker, outcome)) or fallback.get((event, bookmaker)) or {}
        for key, source_key in {
            "sport_key": "sport_key",
            "provider_league": "provider_league",
            "league": "league",
            "competition": "competition",
            "external_market_type": "market_type",
            "provider_event_id": "provider_event_id",
            "bookmaker_key": "bookmaker_key",
            "provider_market_key": "provider_market_key",
            "external_group_id": "external_group_id",
        }.items():
            if item.get(key) in (None, "") and source.get(source_key) not in (None, ""):
                item[key] = source.get(source_key)
        enriched.append(item)
    return enriched


def _opportunity_breakdown(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(row.get(key) or "UNKNOWN")].append(row)
    out: dict[str, dict[str, Any]] = {}
    for value, group_rows in groups.items():
        nets = [_float(row.get("net_edge_after_fee")) for row in group_rows]
        nets = [net for net in nets if net is not None]
        out[value] = {
            "rows": len(group_rows),
            "would_open_buy": sum(1 for row in group_rows if row.get("paper_preview_action") == "WOULD_OPEN_BUY"),
            "positive_below_threshold": sum(1 for row in group_rows if (_float(row.get("net_edge_after_fee")) or 0) > 0 and row.get("paper_preview_action") != "WOULD_OPEN_BUY"),
            "max_net_edge_after_fee": max(nets) if nets else None,
        }
    return dict(sorted(out.items()))


def _multi_columns(rows: list[dict[str, Any]]) -> list[str]:
    base = ["timestamp", "event_name", "home_team", "away_team", "start_time", "sport", "sport_key", "league", "competition", "provider_league", "market_type", "bookmaker", "outcome", "decimal_odds", "line", "handicap", "source", "provider", "provider_event_id", "bookmaker_key", "provider_market_key", "external_group_id"]
    return list(dict.fromkeys([*base, *(key for row in rows for key in row.keys())]))


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, sort_keys=True, default=str) if isinstance(v, (dict, list)) else v for k, v in row.items()})


def _md_table(rows: list[dict[str, Any]], cols: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(cols) + " |", "| " + " | ".join(["---"] * len(cols)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(c, ""))[:100].replace("|", "\\|") for c in cols) + " |")
    return "\n".join(lines)


def _sport_filter(row: dict[str, Any], filter_text: str) -> bool:
    text = " ".join(str(row.get(k, "")) for k in ["key", "group", "title", "description"]).lower()
    return not filter_text or filter_text.lower() in text


def _split_csv(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _safe_args(args: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (args or {}).items() if not any(bad in k.lower() for bad in ["api_key", "authorization", "bearer", "secret", "token"])}


def _rate_remaining(headers: dict[str, Any]) -> Any:
    return headers.get("x-requests-remaining") or headers.get("x-ratelimit-remaining") or headers.get("ratelimit-remaining") or ""


def _counts(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    return dict(Counter(str(row.get(key) or "") for row in rows))


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except Exception:
        return None


def _norm_key(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


__all__ = ["DEFAULT_FOOTBALL_SPORT_KEYS", "list_odds_sports", "collect_football_odds_multi", "run_provider_real_lifecycle_multi", "top_opportunity_rows", "multi_collect_metrics"]
