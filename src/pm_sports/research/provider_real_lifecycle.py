"""Read-only provider -> PM fair value -> WS lifecycle orchestrator."""

from __future__ import annotations

import csv
import json
import shutil
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy as CLOBRetryPolicy
from pm_sports.clients.polymarket_gamma import PolymarketGammaClient, RetryPolicy as GammaRetryPolicy
from pm_sports.config import EffectiveConfig
from pm_sports.config_secrets import is_secret_loaded, load_local_env_if_present
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.market_universe import collect_market_universe, profile_reports_dir, save_market_universe
from pm_sports.data.orderbook_store import collect_orderbook_snapshots, save_orderbook_snapshots
from pm_sports.research.external_fair_value import build_external_fair_value_rows, fair_value_metrics, load_review_csv, save_external_fair_value_report
from pm_sports.research.football_matching import filter_pm_markets_for_provider_matching, load_team_aliases, match_polymarket_to_external, save_matching_report
from pm_sports.research.football_odds_provider_collection import collect_football_odds
from pm_sports.research.lifecycle_token_selection import paper_preview_details, select_lifecycle_tokens
from pm_sports.research.polymarket_ws_stream import run_polymarket_ws_stream

LIFECYCLE_MAX_ODDS_AGE_SECONDS = 300
LIFECYCLE_MAX_PROVIDER_COLLECT_AGE_SECONDS = 300
LIFECYCLE_MAX_BOOK_AGE_SECONDS = 90
LIFECYCLE_MAX_WS_STATE_AGE_SECONDS = 90
LIFECYCLE_MAX_RECONCILIATION_AGE_SECONDS = 90
LIFECYCLE_MAX_FAIR_VALUE_AGE_SECONDS = 300
LIFECYCLE_MAX_READY_CSV_AGE_SECONDS = 600


@dataclass
class ProviderRealLifecycleResult:
    metrics: dict[str, Any]
    paths: dict[str, Any]
    provider: dict[str, Any] = field(default_factory=dict)
    fair_value_rows: list[dict[str, Any]] = field(default_factory=list)
    selected_tokens: list[dict[str, Any]] = field(default_factory=list)
    lifecycle_rows: list[dict[str, Any]] = field(default_factory=list)
    ws_result: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def run_provider_real_lifecycle(config: EffectiveConfig, args: dict[str, Any]) -> ProviderRealLifecycleResult:
    data_dir = config.resolved_data_dir()
    dry_run = bool(args.get("dry_run", True))
    if not dry_run:
        raise ValueError("provider-real-lifecycle is metadata/read-only only; --dry-run must remain true")
    env_loaded = load_local_env_if_present(Path.cwd())
    key_loaded = is_secret_loaded("THE_ODDS_API_KEY")

    market_limit = int(args.get("market_limit") or config.data_collection_market_limit)
    orderbook_limit = int(args.get("orderbook_limit") or config.data_collection_clob_snapshot_limit)
    run_config = _replace_config(config, market_limit=market_limit, orderbook_limit=orderbook_limit)
    safe_parameters = _safe_args(args)

    gamma = PolymarketGammaClient(run_config.gamma_base_url, timeout=run_config.data_collection_request_timeout_seconds, retry_policy=GammaRetryPolicy(run_config.data_collection_max_retries, run_config.data_collection_retry_backoff_seconds))
    markets, market_meta = collect_market_universe(gamma, run_config)
    market_meta.update({"command": "provider-real-lifecycle", "parameters": safe_parameters, "universe_profile": "football_only"})
    market_paths = save_market_universe(markets, market_meta, data_dir)

    clob = CLOBReadOnlyClient(run_config.clob_base_url, timeout=run_config.data_collection_request_timeout_seconds, retry_policy=CLOBRetryPolicy(run_config.data_collection_max_retries, run_config.data_collection_retry_backoff_seconds))
    orderbooks, orderbook_meta = collect_orderbook_snapshots(clob, markets, run_config, limit=orderbook_limit)
    orderbook_meta.update({"command": "provider-real-lifecycle", "parameters": safe_parameters, "universe_profile": "football_only"})
    orderbook_paths = save_orderbook_snapshots(orderbooks, orderbook_meta, data_dir)

    provider_result = collect_football_odds(provider=str(args.get("provider") or "the_odds_api"), sport_key=str(args.get("sport_key") or "soccer_epl"), regions=str(args.get("regions") or "uk,eu"), markets=str(args.get("markets") or "h2h,totals"), odds_format=str(args.get("odds_format") or "decimal"), bookmakers=args.get("bookmakers"), mock=bool(args.get("mock_provider", False)), config=run_config, bookmaker_selection_mode=args.get("bookmaker_selection_mode"), command="provider-real-lifecycle")
    validation = provider_result.get("validation") or {}
    validation_summary = validation.get("summary") or {}
    if not validation_summary.get("valid", False):
        metrics = _base_metrics(markets, orderbooks, provider_result, validation_summary, env_loaded, key_loaded)
        metrics.update(staleness_metrics(provider_result, orderbooks, {}, run_config, ws_result={}, ready_csv=args.get("ready_csv")))
        metrics["stopped_before_matching"] = True
        paths = save_combined_report([], metrics, {}, run_config, data_dir, parameters=safe_parameters, provider_paths=provider_result.get("paths") or {}, market_paths=market_paths, orderbook_paths=orderbook_paths, validation_paths=validation.get("paths") or {})
        return ProviderRealLifecycleResult(metrics=metrics, paths=paths, provider=provider_result, errors=["PROVIDER_VALIDATION_INVALID"])

    aliases = load_team_aliases()
    external_rows = provider_result["rows"]
    filter_result = filter_pm_markets_for_provider_matching(markets, orderbooks, run_config)
    clean_markets = filter_result["supported_markets"]
    match_result = match_polymarket_to_external(clean_markets, external_rows, aliases=aliases)
    match_result["pm_universe_filter_summary"] = filter_result["summary"]
    match_paths = save_matching_report(match_result, run_config, data_dir, universe_profile="football_only", command="provider-real-lifecycle", parameters=safe_parameters, external_rows_count=len(external_rows), polymarket_markets_count=len(clean_markets))
    review_rows = load_review_csv(args.get("review_csv"))
    fair_rows, match_result = build_external_fair_value_rows(clean_markets, orderbooks, external_rows, run_config, match_result=match_result, aliases=aliases, review_rows=review_rows)
    fair_paths = save_external_fair_value_report(fair_rows, match_result, run_config, data_dir, universe_profile="football_only", command="provider-real-lifecycle", parameters=safe_parameters)
    fair_metrics = fair_value_metrics(fair_rows, match_result)

    selection = select_lifecycle_tokens(fair_value_rows=fair_rows, orderbooks=orderbooks, config=run_config, data_dir=str(data_dir), max_tokens=int(args.get("max_tokens") or 10), include_research_candidates=bool(args.get("include_research_candidates", False)), track_high_confidence=bool(args.get("track_high_confidence", False)), fallback_executable=bool(args.get("fallback_executable", True)))
    selection_tokens = selection["tokens"]

    ws_result: dict[str, Any] = {}
    if selection_tokens:
        ws_result = run_polymarket_ws_stream(selection_mode="explicit_tokens", token_ids=[row["token_id"] for row in selection_tokens], max_tokens=int(args.get("max_tokens") or 10), duration_seconds=float(args.get("ws_duration_seconds") or 60), max_messages=args.get("ws_max_messages"), mock=bool(args.get("mock_ws", False)), config=run_config, enable_reconciliation=bool(args.get("enable_reconciliation", True)), reconciliation_interval_seconds=args.get("reconciliation_interval_seconds"), candidate_lifecycle=True, fair_value_csv=fair_paths.get("latest_processed_csv"), ready_csv=None, include_research_candidates=bool(args.get("include_research_candidates", False)) or bool(args.get("track_high_confidence", False)), min_edge_net=args.get("min_edge_net"), max_spread=args.get("max_spread"), command="provider-real-lifecycle-ws")

    freshness_by_token = build_book_freshness(ws_result=ws_result, collected_orderbooks=orderbooks, selected_tokens=selection_tokens, config=run_config)
    stale = staleness_metrics(provider_result, orderbooks, fair_paths, run_config, ws_result=ws_result, ready_csv=args.get("ready_csv"), book_freshness=freshness_by_token)
    selection_tokens = apply_final_previews(selection_tokens, freshness_by_token, stale, run_config)
    lifecycle_rows = enrich_lifecycle_rows(ws_result.get("lifecycle_rows") or [], selection_tokens, freshness_by_token=freshness_by_token, config=run_config)

    metrics = _base_metrics(markets, orderbooks, provider_result, validation_summary, env_loaded, key_loaded)
    metrics.update(fair_metrics)
    preview_summary = paper_preview_summary(selection_tokens)
    metrics.update({"clean_pm_markets": len(clean_markets), "high_confidence_matches": sum(1 for item in match_result.get("matched", []) if item.get("decision") == "MATCH_HIGH_CONFIDENCE"), "tokens_selected": len(selection_tokens), "selection_source_counts": _counts(selection_tokens, "selection_source"), "lifecycle_mode_counts": _counts(selection_tokens, "lifecycle_mode"), "preview_summary": preview_summary, "would_open_buy": preview_summary.get("would_open_buy", 0), "would_not_trade": preview_summary.get("would_not_trade", 0), "avg_net_edge_after_fee": preview_summary.get("avg_net_edge_after_fee"), "max_net_edge_after_fee": preview_summary.get("max_net_edge_after_fee"), "lifecycle_rows": len(lifecycle_rows), "lifecycle_still": sum(1 for row in lifecycle_rows if _truthy(row.get("is_still_candidate_ws"))), "lifecycle_lost": sum(1 for row in lifecycle_rows if not _truthy(row.get("is_still_candidate_ws"))), "paper_preview_counts": _counts(selection_tokens, "paper_preview_reason"), "paper_preview_action_counts": _counts(selection_tokens, "paper_preview_action"), "ws_messages": (ws_result.get("metrics") or {}).get("messages_received", 0), "ws_processed_events": (ws_result.get("metrics") or {}).get("processed_events", 0), "reconciliation_count": (ws_result.get("metrics") or {}).get("reconciliation_count", 0), "reconciliation_status_counts": _counts(ws_result.get("reconciliation_rows") or [], "reconciliation_status"), **stale})
    processed_paths = save_processed_lifecycle(lifecycle_rows, metrics, data_dir)
    preview_paths = save_paper_readiness_preview(selection_tokens, metrics, run_config, data_dir, parameters=safe_parameters)
    combined_paths = save_combined_report(lifecycle_rows, metrics, selection_tokens, run_config, data_dir, parameters=safe_parameters, provider_paths=provider_result.get("paths") or {}, market_paths=market_paths, orderbook_paths=orderbook_paths, validation_paths=validation.get("paths") or {}, matching_paths=match_paths, fair_paths=fair_paths, ws_paths=ws_result.get("paths") or {}, processed_paths=processed_paths, paper_preview_paths=preview_paths)
    return ProviderRealLifecycleResult(metrics=metrics, paths={**combined_paths, **{f"paper_preview_{k}": v for k, v in preview_paths.items()}}, provider=provider_result, fair_value_rows=fair_rows, selected_tokens=selection_tokens, lifecycle_rows=lifecycle_rows, ws_result=ws_result)


def _replace_config(config: EffectiveConfig, *, market_limit: int, orderbook_limit: int) -> EffectiveConfig:
    return replace(config, data_collection_universe_profile="football_only", data_collection_football_only=True, data_collection_sports_only=True, data_collection_market_limit=market_limit, data_collection_clob_snapshot_limit=orderbook_limit)


def staleness_metrics(provider_result: dict[str, Any], orderbooks: list[dict[str, Any]], fair_paths: dict[str, Any], config: EffectiveConfig, *, ws_result: dict[str, Any] | None = None, ready_csv: str | Path | None = None, book_freshness: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    provider_ts = ((provider_result.get("provider_metadata") or {}).get("request_timestamp"))
    odds_age = _age_seconds(provider_ts, now)
    provider_collect_age = _age_seconds(provider_ts, now)
    book_ages = [_age_seconds(row.get("timestamp"), now) for row in orderbooks if row.get("timestamp")]
    max_initial_book_age = max([age for age in book_ages if age is not None], default=None)
    ws_states = (ws_result or {}).get("states") or []
    ws_update_ages = [_age_seconds(row.get("last_updated_at"), now) for row in ws_states if row.get("last_updated_at")]
    ws_last_update_age = min([age for age in ws_update_ages if age is not None], default=None)
    recon_rows = (ws_result or {}).get("reconciliation_rows") or []
    recon_ages = [_age_seconds(row.get("checked_at"), now) for row in recon_rows if row.get("checked_at")]
    recon_age = min([age for age in recon_ages if age is not None], default=None)
    fair_generated = _artifact_generated_at(fair_paths.get("latest_processed_csv_meta") or fair_paths.get("processed_csv_meta"))
    fair_age = _age_seconds(fair_generated, now)
    ready_age = _ready_csv_age_seconds(ready_csv, config, now)

    stale_reasons: list[str] = []
    if odds_age is not None and odds_age > _threshold(config, "lifecycle_max_odds_age_seconds", LIFECYCLE_MAX_ODDS_AGE_SECONDS):
        stale_reasons.append("STALE_ODDS")
    if provider_collect_age is not None and provider_collect_age > _threshold(config, "lifecycle_max_provider_collect_age_seconds", LIFECYCLE_MAX_PROVIDER_COLLECT_AGE_SECONDS):
        stale_reasons.append("STALE_ODDS")
    if fair_age is not None and fair_age > _threshold(config, "lifecycle_max_fair_value_age_seconds", LIFECYCLE_MAX_FAIR_VALUE_AGE_SECONDS):
        stale_reasons.append("STALE_FAIR_VALUE")
    if ready_age is not None and ready_age > _threshold(config, "lifecycle_max_ready_csv_age_seconds", LIFECYCLE_MAX_READY_CSV_AGE_SECONDS):
        stale_reasons.append("STALE_READY_CSV")
    token_reasons = [str(row.get("staleness_status") or "") for row in (book_freshness or {}).values() if str(row.get("staleness_status") or "") not in {"", "FRESH"}]
    stale_reasons.extend(token_reasons)
    stale_counts = _count_strings(stale_reasons)
    book_source_counts = _count_strings(str(row.get("book_freshness_source_used") or "MISSING") for row in (book_freshness or {}).values())
    fresh_preview_count = sum(1 for row in (book_freshness or {}).values() if row.get("staleness_status") == "FRESH")
    return {
        "odds_timestamp_age_seconds": odds_age,
        "provider_collect_age_seconds": provider_collect_age,
        "pm_orderbook_initial_age_seconds": max_initial_book_age,
        "pm_orderbook_age_seconds": max_initial_book_age,
        "ws_last_update_age_seconds": ws_last_update_age,
        "rest_last_reconciliation_age_seconds": recon_age,
        "fair_value_generated_at": fair_generated,
        "fair_value_age_seconds": fair_age,
        "ready_csv_age_seconds": ready_age,
        "book_freshness_source_counts": book_source_counts,
        "book_freshness_source_used": next(iter(book_source_counts), "MISSING") if len(book_source_counts) == 1 else book_source_counts,
        "stale_counts_by_type": stale_counts,
        "fresh_preview_count": fresh_preview_count,
        "any_stale": bool(stale_counts),
        "max_odds_age_seconds": _threshold(config, "lifecycle_max_odds_age_seconds", LIFECYCLE_MAX_ODDS_AGE_SECONDS),
        "max_provider_collect_age_seconds": _threshold(config, "lifecycle_max_provider_collect_age_seconds", LIFECYCLE_MAX_PROVIDER_COLLECT_AGE_SECONDS),
        "max_book_age_seconds": _threshold(config, "lifecycle_max_book_age_seconds", LIFECYCLE_MAX_BOOK_AGE_SECONDS),
        "max_ws_state_age_seconds": _threshold(config, "lifecycle_max_ws_state_age_seconds", LIFECYCLE_MAX_WS_STATE_AGE_SECONDS),
        "max_reconciliation_age_seconds": _threshold(config, "lifecycle_max_reconciliation_age_seconds", LIFECYCLE_MAX_RECONCILIATION_AGE_SECONDS),
        "max_fair_value_age_seconds": _threshold(config, "lifecycle_max_fair_value_age_seconds", LIFECYCLE_MAX_FAIR_VALUE_AGE_SECONDS),
        "max_ready_csv_age_seconds": _threshold(config, "lifecycle_max_ready_csv_age_seconds", LIFECYCLE_MAX_READY_CSV_AGE_SECONDS),
    }


def build_book_freshness(*, ws_result: dict[str, Any], collected_orderbooks: list[dict[str, Any]], selected_tokens: list[dict[str, Any]], config: EffectiveConfig) -> dict[str, dict[str, Any]]:
    now = datetime.now(timezone.utc)
    latest_recon: dict[str, dict[str, Any]] = {}
    for row in ws_result.get("reconciliation_rows") or []:
        token = str(row.get("token_id") or "")
        if token:
            latest_recon[token] = row
    states = {str(row.get("token_id") or ""): row for row in ws_result.get("states") or []}
    collected = {str(row.get("token_id") or ""): row for row in collected_orderbooks}
    output: dict[str, dict[str, Any]] = {}
    for selected in selected_tokens:
        token = str(selected.get("token_id") or "")
        recon = latest_recon.get(token, {})
        state = states.get(token, {})
        book = collected.get(token, {})
        output[token] = resolve_book_freshness(token, recon=recon, state=state, collected_book=book, now=now, config=config)
    return output


def resolve_book_freshness(token: str, *, recon: dict[str, Any], state: dict[str, Any], collected_book: dict[str, Any], now: datetime, config: EffectiveConfig) -> dict[str, Any]:
    recon_age = _age_seconds(recon.get("checked_at"), now)
    if recon and recon.get("reconciliation_status") == "MATCH" and recon_age is not None and recon_age <= _threshold(config, "lifecycle_max_reconciliation_age_seconds", LIFECYCLE_MAX_RECONCILIATION_AGE_SECONDS) and _has_bid_ask(recon, "rest_best_bid", "rest_best_ask"):
        return _freshness_row(token, source="REST_RECONCILIATION", status="FRESH", bid=recon.get("rest_best_bid"), ask=recon.get("rest_best_ask"), depth=recon.get("rest_depth_top"), checked_at=recon.get("checked_at"), age=recon_age, rest=recon)
    ws_age = _age_seconds(state.get("last_updated_at"), now)
    if state and ws_age is not None and ws_age <= _threshold(config, "lifecycle_max_ws_state_age_seconds", LIFECYCLE_MAX_WS_STATE_AGE_SECONDS) and _has_bid_ask(state, "best_bid", "best_ask"):
        return _freshness_row(token, source="WS_BOOK_STATE", status="FRESH", bid=state.get("best_bid"), ask=state.get("best_ask"), depth=state.get("depth_top"), checked_at=state.get("last_updated_at"), age=ws_age, rest=recon)
    initial_age = _age_seconds(state.get("first_seen_at"), now)
    if state and initial_age is not None and initial_age <= _threshold(config, "lifecycle_max_book_age_seconds", LIFECYCLE_MAX_BOOK_AGE_SECONDS) and _has_bid_ask(state, "initial_rest_best_bid", "initial_rest_best_ask"):
        return _freshness_row(token, source="INITIAL_REST_SNAPSHOT", status="FRESH", bid=state.get("initial_rest_best_bid"), ask=state.get("initial_rest_best_ask"), depth=state.get("initial_rest_depth_top"), checked_at=state.get("first_seen_at"), age=initial_age, rest=recon)
    collected_age = _age_seconds(collected_book.get("timestamp"), now)
    if collected_book and collected_age is not None and collected_age <= _threshold(config, "lifecycle_max_book_age_seconds", LIFECYCLE_MAX_BOOK_AGE_SECONDS) and _has_bid_ask(collected_book, "best_bid", "best_ask"):
        return _freshness_row(token, source="COLLECTED_ORDERBOOK", status="FRESH", bid=collected_book.get("best_bid"), ask=collected_book.get("best_ask"), depth=collected_book.get("depth_top"), checked_at=collected_book.get("timestamp"), age=collected_age, rest=recon)
    status = "STALE_ORDERBOOK"
    if recon and recon_age is not None and recon_age > _threshold(config, "lifecycle_max_reconciliation_age_seconds", LIFECYCLE_MAX_RECONCILIATION_AGE_SECONDS):
        status = "STALE_RECONCILIATION"
    elif state and ws_age is not None and ws_age > _threshold(config, "lifecycle_max_ws_state_age_seconds", LIFECYCLE_MAX_WS_STATE_AGE_SECONDS):
        status = "STALE_WS_STATE"
    return _freshness_row(token, source="MISSING", status=status, bid=None, ask=None, depth=None, checked_at="", age=None, rest=recon)


def apply_final_previews(selected: list[dict[str, Any]], freshness_by_token: dict[str, dict[str, Any]], stale: dict[str, Any], config: EffectiveConfig) -> list[dict[str, Any]]:
    global_stale = [reason for reason in (stale.get("stale_counts_by_type") or {}).keys() if reason in {"STALE_ODDS", "STALE_FAIR_VALUE", "STALE_READY_CSV"}]
    output = []
    for row in selected:
        item = dict(row)
        fresh = freshness_by_token.get(str(item.get("token_id") or ""), {})
        book_status = str(fresh.get("staleness_status") or "")
        stale_reasons = list(global_stale)
        if book_status and book_status != "FRESH":
            stale_reasons.append(book_status)
        bid = _float_or_none(fresh.get("preview_book_best_bid", item.get("best_bid")))
        ask = _float_or_none(fresh.get("preview_book_best_ask", item.get("best_ask")))
        depth = _float_or_none(fresh.get("preview_book_depth_top", item.get("depth_top")))
        spread = ask - bid if bid is not None and ask is not None else _float_or_none(item.get("spread"))
        item.update(fresh)
        item.update({"best_bid": bid if bid is not None else "", "best_ask": ask if ask is not None else "", "spread": spread if spread is not None else "", "depth_top": depth if depth is not None else ""})
        item.update(paper_preview_details(item, best_bid=bid, best_ask=ask, spread=spread, depth=depth, no_action=_truthy(item.get("no_action_tracking_only")), config=config, stale_reasons=stale_reasons))
        output.append(item)
    return output


def enrich_lifecycle_rows(rows: list[dict[str, Any]], selected: list[dict[str, Any]], *, freshness_by_token: dict[str, dict[str, Any]], config: EffectiveConfig) -> list[dict[str, Any]]:
    by_token = {row["token_id"]: row for row in selected}
    output = []
    for row in rows:
        if str(row.get("token_id") or "") not in by_token:
            continue
        item = dict(row)
        sel = by_token.get(str(item.get("token_id") or ""), {})
        item.update({key: sel.get(key, item.get(key, "")) for key in ["selection_source", "paper_preview_action", "paper_preview_reason", "paper_preview_notional", "lifecycle_mode", "gross_edge", "net_edge_after_fee", "estimated_fee_per_share", "fee_rate_used", "fee_model_used", "book_freshness_source_used", "staleness_status", "preview_book_best_bid", "preview_book_best_ask", "preview_book_depth_top", "fair_prob", "fair_prob_source", "external_event_name", "external_outcome", "bookmaker", "overround", "provider_timestamp", "odds_timestamp"]})
        if not item.get("external_fair_prob") and sel.get("fair_prob") not in (None, ""):
            item["external_fair_prob"] = sel.get("fair_prob")
        output.append(item)
    return output


def save_processed_lifecycle(rows: list[dict[str, Any]], metrics: dict[str, Any], data_dir: Path) -> dict[str, Path]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = data_dir / "processed" / "lifecycle"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"provider_real_lifecycle_{stamp}.csv"
    jsonl_path = out_dir / f"provider_real_lifecycle_{stamp}.jsonl"
    _write_csv(csv_path, rows)
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
    return {"processed_csv": csv_path, "processed_jsonl": jsonl_path}


def save_paper_readiness_preview(rows: list[dict[str, Any]], metrics: dict[str, Any], config: EffectiveConfig, data_dir: Path, *, parameters: dict[str, Any]) -> dict[str, Path]:
    parameters = _safe_args(parameters or {})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    reports = profile_reports_dir(data_dir, "football_only")
    reports.mkdir(parents=True, exist_ok=True)
    csv_path = reports / f"paper_readiness_preview_{stamp}.csv"
    md_path = reports / f"paper_readiness_preview_{stamp}.md"
    meta_path = reports / f"paper_readiness_preview_{stamp}.meta.json"
    latest_csv = reports / "paper_readiness_preview_latest.csv"
    latest_md = reports / "paper_readiness_preview_latest.md"
    latest_meta = reports / "paper_readiness_preview_latest.meta.json"
    _write_csv(csv_path, rows)
    summary = paper_preview_summary(rows)
    md_path.write_text(render_paper_preview_markdown(summary, rows, config), encoding="utf-8")
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(), "config_hash": config.config_hash, "parameters": parameters, "summary": summary, "metrics": metrics, "paths": {"csv": str(csv_path), "markdown": str(md_path)}, "safety_flags": safety_flags(config)}
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    shutil.copyfile(csv_path, latest_csv)
    shutil.copyfile(md_path, latest_md)
    shutil.copyfile(meta_path, latest_meta)
    run_meta = {"generated_at": meta["generated_at"], "config_hash": config.config_hash, "effective_config": config.to_dict(), "command": "provider-real-lifecycle-paper-preview", "parameters": parameters, "source_endpoints": ["metadata generated from read-only provider/PM market data"], "errors": [], "safety_flags": safety_flags(config)}
    return {"csv": csv_path, "markdown": md_path, "meta_json": meta_path, "latest_csv": latest_csv, "latest_markdown": latest_md, "latest_meta_json": latest_meta, "csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta), "md_meta": write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta)}


def paper_preview_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    gross = [_float_or_none(row.get("gross_edge")) for row in rows]
    net = [_float_or_none(row.get("net_edge_after_fee")) for row in rows]
    gross_vals = [x for x in gross if x is not None]
    net_vals = [x for x in net if x is not None]
    reasons = _counts(rows, "paper_preview_reason")
    return {"rows": len(rows), "would_open_buy": sum(1 for row in rows if row.get("paper_preview_action") == "WOULD_OPEN_BUY"), "would_not_trade": sum(1 for row in rows if row.get("paper_preview_action") != "WOULD_OPEN_BUY"), "reasons": reasons, "lifecycle_modes": _counts(rows, "lifecycle_mode"), "book_health_only": sum(1 for row in rows if row.get("lifecycle_mode") == "BOOK_HEALTH_ONLY"), "fair_value_tracking": sum(1 for row in rows if row.get("lifecycle_mode") == "FAIR_VALUE_TRACKING"), "missing_fair_prob": reasons.get("MISSING_FAIR_PROB", 0), "avg_gross_edge": sum(gross_vals) / len(gross_vals) if gross_vals else None, "max_gross_edge": max(gross_vals) if gross_vals else None, "avg_net_edge_after_fee": sum(net_vals) / len(net_vals) if net_vals else None, "max_net_edge_after_fee": max(net_vals) if net_vals else None, "stale_blocked": sum(count for reason, count in reasons.items() if reason.startswith("STALE_")), "fee_blocked": reasons.get("NET_EDGE_TOO_SMALL_AFTER_FEE", 0), "blocked_by_fee": reasons.get("NET_EDGE_TOO_SMALL_AFTER_FEE", 0), "spread_blocked": reasons.get("SPREAD_TOO_WIDE", 0)}


def save_combined_report(rows: list[dict[str, Any]], metrics: dict[str, Any], selected: list[dict[str, Any]] | dict[str, Any], config: EffectiveConfig, data_dir: Path, *, parameters: dict[str, Any] | None = None, **path_groups: Any) -> dict[str, Path]:
    parameters = _safe_args(parameters or {})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    reports = profile_reports_dir(data_dir, "football_only")
    reports.mkdir(parents=True, exist_ok=True)
    csv_path = reports / f"provider_real_lifecycle_{stamp}.csv"
    md_path = reports / f"provider_real_lifecycle_{stamp}.md"
    meta_path = reports / f"provider_real_lifecycle_{stamp}.meta.json"
    latest_csv = reports / "provider_real_lifecycle_latest.csv"
    latest_md = reports / "provider_real_lifecycle_latest.md"
    latest_meta = reports / "provider_real_lifecycle_latest.meta.json"
    _write_csv(csv_path, rows)
    md_path.write_text(render_combined_markdown(metrics, rows, path_groups), encoding="utf-8")
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(), "config_hash": config.config_hash, "parameters": parameters, "thresholds": lifecycle_thresholds(config), "fees": fee_config(config), "metrics": metrics, "paths": {k: {kk: str(vv) for kk, vv in (v or {}).items()} for k, v in path_groups.items()}, "report_csv": str(csv_path), "report_markdown": str(md_path), "safety_flags": safety_flags(config)}
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    shutil.copyfile(csv_path, latest_csv)
    shutil.copyfile(md_path, latest_md)
    shutil.copyfile(meta_path, latest_meta)
    run_meta = {"generated_at": meta["generated_at"], "config_hash": config.config_hash, "effective_config": config.to_dict(), "command": "provider-real-lifecycle", "parameters": parameters, "source_endpoints": ["The Odds API read-only", "Gamma markets read-only", "CLOB /book read-only", "public market websocket"], "errors": [], "safety_flags": safety_flags(config)}
    return {"report_csv": csv_path, "report_markdown": md_path, "report_meta_json": meta_path, "latest_report_csv": latest_csv, "latest_report_markdown": latest_md, "latest_report_meta_json": latest_meta, "report_csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta), "report_md_meta": write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta)}


def render_combined_markdown(metrics: dict[str, Any], rows: list[dict[str, Any]], path_groups: dict[str, Any]) -> str:
    return "\n".join(["# Provider real lifecycle", "", "## Provider odds", f"- provider_rows: {metrics.get('provider_rows')}", f"- valid_groups: {metrics.get('valid_groups')}", "", "## PM universe", f"- pm_markets: {metrics.get('pm_markets')}", f"- clean_pm_markets: {metrics.get('clean_pm_markets')}", "", "## Fair value", f"- high_confidence_matches: {metrics.get('high_confidence_matches')}", f"- research_candidates: {metrics.get('research_candidates')}", f"- eligible_for_paper: {metrics.get('eligible_for_paper')}", "", "## Staleness", f"- stale_counts_by_type: {metrics.get('stale_counts_by_type')}", f"- book_freshness_source_counts: {metrics.get('book_freshness_source_counts')}", f"- fresh_preview_count: {metrics.get('fresh_preview_count')}", "", "## Fee-aware paper preview", f"- paper_preview_counts: {metrics.get('paper_preview_counts')}", f"- paper_preview_action_counts: {metrics.get('paper_preview_action_counts')}", "", "## WS lifecycle", f"- tokens_selected: {metrics.get('tokens_selected')}", f"- lifecycle_rows: {metrics.get('lifecycle_rows')}", f"- lifecycle_still: {metrics.get('lifecycle_still')}", f"- lifecycle_lost: {metrics.get('lifecycle_lost')}", f"- reconciliation_status_counts: {metrics.get('reconciliation_status_counts')}", "", "## Top lifecycle rows", _markdown_table(rows[:20], ["token_id", "question", "outcome", "selection_source", "current_ask", "current_buy_net_edge", "lifecycle_mode", "paper_preview_reason", "book_freshness_source_used"]), "", "## Paths", *[f"- {group}.{name}: `{path}`" for group, paths in path_groups.items() for name, path in (paths or {}).items()], "", "## Safety", "No trading, no orders, no wallet, no authenticated Polymarket endpoints, no user WS channel, no signing, no broker, no paper execution.", ""])


def render_paper_preview_markdown(summary: dict[str, Any], rows: list[dict[str, Any]], config: EffectiveConfig) -> str:
    return "\n".join(["# Paper readiness preview (metadata only)", "", *[f"- {key}: {value}" for key, value in summary.items()], "", "## Rows", _markdown_table(rows[:50], ["token_id", "question", "outcome", "selection_source", "paper_preview_action", "paper_preview_reason", "fair_prob", "executable_buy_price", "gross_edge", "estimated_fee_per_share", "net_edge_after_fee", "book_freshness_source_used", "staleness_status"]), "", "## Safety", *[f"- {key}: {value}" for key, value in safety_flags(config).items()], "", "Metadata only: no broker, no cash, no orders, no paper execution.", ""])


def _base_metrics(markets: list[dict[str, Any]], orderbooks: list[dict[str, Any]], provider_result: dict[str, Any], validation_summary: dict[str, Any], env_loaded: bool, key_loaded: bool) -> dict[str, Any]:
    return {"provider_rows": len(provider_result.get("rows") or []), "raw_provider_rows": len(provider_result.get("raw_rows_normalized") or []), "valid_groups": validation_summary.get("valid_groups", 0), "validation_valid": bool(validation_summary.get("valid", False)), "pm_markets": len(markets), "pm_orderbooks": len(orderbooks), "local_env_loaded": env_loaded, "external_odds_provider_configured": key_loaded}


def lifecycle_thresholds(config: EffectiveConfig) -> dict[str, Any]:
    return {"max_odds_age_seconds": _threshold(config, "lifecycle_max_odds_age_seconds", LIFECYCLE_MAX_ODDS_AGE_SECONDS), "max_provider_collect_age_seconds": _threshold(config, "lifecycle_max_provider_collect_age_seconds", LIFECYCLE_MAX_PROVIDER_COLLECT_AGE_SECONDS), "max_book_age_seconds": _threshold(config, "lifecycle_max_book_age_seconds", LIFECYCLE_MAX_BOOK_AGE_SECONDS), "max_ws_state_age_seconds": _threshold(config, "lifecycle_max_ws_state_age_seconds", LIFECYCLE_MAX_WS_STATE_AGE_SECONDS), "max_reconciliation_age_seconds": _threshold(config, "lifecycle_max_reconciliation_age_seconds", LIFECYCLE_MAX_RECONCILIATION_AGE_SECONDS), "max_fair_value_age_seconds": _threshold(config, "lifecycle_max_fair_value_age_seconds", LIFECYCLE_MAX_FAIR_VALUE_AGE_SECONDS), "max_ready_csv_age_seconds": _threshold(config, "lifecycle_max_ready_csv_age_seconds", LIFECYCLE_MAX_READY_CSV_AGE_SECONDS)}


def fee_config(config: EffectiveConfig) -> dict[str, Any]:
    return {"default_taker_fee_rate": getattr(config, "fees_default_taker_fee_rate", 0.0), "sports_taker_fee_rate": getattr(config, "fees_sports_taker_fee_rate", 0.03), "maker_fee_rate": getattr(config, "fees_maker_fee_rate", 0.0), "paper_preview_use_taker_fee": getattr(config, "paper_preview_use_taker_fee", True), "paper_preview_slippage_buffer": getattr(config, "paper_preview_slippage_buffer", 0.0), "paper_preview_min_net_edge_after_fee": getattr(config, "paper_preview_min_net_edge_after_fee", 0.02), "require_review_for_would_open_buy": getattr(config, "paper_preview_require_review_for_would_open_buy", False)}


def safety_flags(config: EffectiveConfig) -> dict[str, Any]:
    return {"paper_mode": bool(config.paper_mode), "live_trading_enabled": bool(config.live_trading_enabled), "read_only_provider_odds": True, "read_only_polymarket_market_data": True, "user_ws_channel": False, "orders_enabled": False, "wallet_required": False, "broker_used": False, "paper_execution_used": False}


def _freshness_row(token: str, *, source: str, status: str, bid: Any, ask: Any, depth: Any, checked_at: Any, age: Any, rest: dict[str, Any]) -> dict[str, Any]:
    return {"token_id": token, "book_freshness_source_used": source, "staleness_status": status, "preview_book_best_bid": bid if bid is not None else "", "preview_book_best_ask": ask if ask is not None else "", "preview_book_depth_top": depth if depth is not None else "", "preview_book_checked_at": checked_at or "", "preview_book_age_seconds": age if age is not None else "", "final_rest_best_bid": rest.get("rest_best_bid", ""), "final_rest_best_ask": rest.get("rest_best_ask", ""), "final_rest_depth_top": rest.get("rest_depth_top", ""), "final_rest_status": rest.get("reconciliation_status", rest.get("rest_status", "")), "final_rest_error": rest.get("error", "")}


def _has_bid_ask(row: dict[str, Any], bid_key: str, ask_key: str) -> bool:
    return _float_or_none(row.get(bid_key)) is not None and _float_or_none(row.get(ask_key)) is not None


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = list(dict.fromkeys(key for row in rows for key in row.keys())) or ["empty"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, sort_keys=True, default=str) if isinstance(value, (dict, list)) else value for key, value in row.items()})


def _markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(c, ""))[:100].replace("|", "\\|") for c in columns) + " |")
    return "\n".join(lines)


def _safe_args(args: dict[str, Any]) -> dict[str, Any]:
    safe = {}
    for k, v in args.items():
        key = k.lower()
        if "secret" in key or "authorization" in key or "bearer" in key or "token" in key or "api_key" in key or key.endswith("_key") and key not in {"sport_key"}:
            continue
        safe[k] = v
    return safe


def _counts(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "")
        out[value] = out.get(value, 0) + 1
    return out


def _count_strings(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for value in values:
        key = str(value or "")
        if not key:
            continue
        out[key] = out.get(key, 0) + 1
    return out


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes", "y"}


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _age_seconds(value: Any, now: datetime) -> float | None:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now - dt).total_seconds())
    except Exception:
        return None


def _artifact_generated_at(path_value: Any) -> str | None:
    if not path_value:
        return None
    path = Path(str(path_value))
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text()).get("generated_at")
    except Exception:
        return None


def _ready_csv_age_seconds(ready_csv: str | Path | None, config: EffectiveConfig, now: datetime) -> float | None:
    if not ready_csv:
        return None
    source: Path | None = Path(ready_csv)
    if not source.exists():
        return None
    meta = Path(str(source) + ".meta.json")
    generated = _artifact_generated_at(meta)
    if generated:
        return _age_seconds(generated, now)
    return max(0.0, now.timestamp() - source.stat().st_mtime)


def _threshold(config: EffectiveConfig, attr: str, default: int) -> int:
    return int(getattr(config, attr, default) or default)


__all__ = [
    "ProviderRealLifecycleResult",
    "run_provider_real_lifecycle",
    "staleness_metrics",
    "build_book_freshness",
    "resolve_book_freshness",
    "apply_final_previews",
    "paper_preview_summary",
    "LIFECYCLE_MAX_ODDS_AGE_SECONDS",
    "LIFECYCLE_MAX_BOOK_AGE_SECONDS",
    "LIFECYCLE_MAX_FAIR_VALUE_AGE_SECONDS",
]
