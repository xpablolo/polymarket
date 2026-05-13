"""Diagnostics for football provider odds vs manual odds and Polymarket markets.

Read-only reporting only: this module never imports broker/backtest/paper/live runner
code and never places or prepares orders.
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Mapping

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import artifact_metadata_path, write_artifact_metadata
from pm_sports.data.market_universe import load_latest_market_universe, profile_reports_dir
from pm_sports.data.orderbook_store import load_latest_orderbook_snapshots
from pm_sports.math.odds_math import external_odds_group_key, normalize_external_market_type
from pm_sports.research.football_matching import (
    DEFAULT_MAX_TIME_DIFF_MINUTES,
    filter_pm_markets_for_provider_matching,
    group_external_odds_rows,
    load_team_aliases,
    normalize_team_name as _normalize_team_name,
    normalize_text,
    parse_datetime,
    resolve_pm_event_time,
)

MANUAL_PROVIDER_STATUSES = {
    "EXACT_MATCH",
    "FUZZY_EVENT_MATCH",
    "MARKET_TYPE_MISMATCH",
    "OUTCOME_MISMATCH",
    "LINE_MISMATCH",
    "TIME_MISMATCH",
    "NO_PROVIDER_MATCH",
    "NO_MANUAL_MATCH",
    "AMBIGUOUS_PROVIDER_MATCH",
}
PROVIDER_PM_STATUSES = {
    "WOULD_MATCH_HIGH_CONFIDENCE",
    "NAME_ALIAS_NEEDED",
    "TIME_MISMATCH",
    "MARKET_TYPE_MISMATCH",
    "OUTCOME_MISMATCH",
    "LINE_MISMATCH",
    "NO_PM_EVENT_MATCH",
    "NO_PM_MARKET_TYPE_MATCH",
    "PM_BOOK_NOT_EXECUTABLE",
    "UNSUPPORTED_PM_MARKET_TYPE",
    "AMBIGUOUS_PM_MATCH",
}
SUPPORTED_PM_MARKET_TYPES = {"match_winner", "draw", "over_under", "spread", "handicap", "to_advance", "tournament_winner", "next_goal"}
COMMON_ALIAS_TARGETS = {
    "wolves": "wolverhampton wanderers",
    "wolverhampton": "wolverhampton wanderers",
    "west ham": "west ham united",
    "brighton": "brighton and hove albion",
    "man city": "manchester city",
    "man utd": "manchester united",
    "man united": "manchester united",
    "spurs": "tottenham hotspur",
    "tottenham": "tottenham hotspur",
    "newcastle": "newcastle united",
    "forest": "nottingham forest",
}

MANUAL_VS_PROVIDER_COLUMNS = [
    "manual_event_name",
    "manual_home_team",
    "manual_away_team",
    "manual_start_time",
    "manual_market_type",
    "manual_outcome",
    "manual_line",
    "provider_event_name",
    "provider_home_team",
    "provider_away_team",
    "provider_start_time",
    "provider_market_type",
    "provider_outcome",
    "provider_line",
    "provider_bookmaker",
    "bookmaker_key",
    "event_similarity",
    "home_similarity",
    "away_similarity",
    "time_diff_minutes",
    "event_match",
    "time_match",
    "market_type_match",
    "outcome_match",
    "line_match",
    "match_status",
    "rejection_reason",
]
PROVIDER_VS_PM_COLUMNS = [
    "provider_event_name",
    "provider_home_team",
    "provider_away_team",
    "provider_start_time",
    "provider_market_type",
    "provider_outcomes",
    "provider_line",
    "provider_bookmaker",
    "bookmaker_key",
    "external_group_id",
    "pm_question",
    "pm_market_id",
    "pm_event_id",
    "pm_start_time",
    "pm_time_used",
    "pm_time_source",
    "pm_market_type",
    "pm_line",
    "pm_outcomes",
    "pm_enable_order_book",
    "pm_book_has_bid",
    "pm_book_has_ask",
    "pm_book_spread",
    "pm_book_depth_top",
    "event_similarity",
    "team_match_score",
    "time_match_score",
    "market_type_match_score",
    "outcome_match_score",
    "line_match_score",
    "final_match_score",
    "time_diff_minutes",
    "time_alignment_status",
    "book_quality",
    "diagnostic_status",
    "diagnostic_reason",
]
ALIAS_COLUMNS = [
    "raw_name_a",
    "raw_name_b",
    "normalized",
    "similarity",
    "source",
    "suggested_alias_key",
    "suggested_alias_value",
    "confidence",
    "reason",
    "recommended_action",
]
BOOKMAKER_COVERAGE_COLUMNS = [
    "bookmaker_key",
    "bookmaker",
    "provider_events",
    "valid_groups",
    "h2h_groups",
    "totals_groups",
    "avg_overround",
    "max_overround",
    "events_matched_to_pm",
    "potential_pm_matches",
    "coverage_score",
    "priority_rank",
    "observed_rank",
    "recommendation",
]


def load_manual_odds_csv(path: str | Path | None) -> list[dict[str, Any]]:
    if not path:
        return []
    p = Path(path)
    if not p.exists():
        return []
    return [_canonical_odds_row(row, source_kind="manual") for row in _load_csv(p)]


def load_provider_odds_csv(path: str | Path) -> list[dict[str, Any]]:
    p = _resolve_latest_path(path, default=Path("data/processed/external_odds/the_odds_api_football_odds_latest.csv"))
    if not p.exists():
        raise FileNotFoundError(f"provider odds CSV not found: {p}")
    return [_canonical_odds_row(row, source_kind="provider") for row in _load_csv(p)]


def load_pm_football_universe(path: str | Path | None, data_dir: str | Path = "data") -> list[dict[str, Any]]:
    if path is None or str(path).strip().lower() in {"", "latest"}:
        rows = load_latest_market_universe(data_dir, universe_profile="football_only")
    else:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"PM markets file not found: {p}")
        rows = _load_jsonl_or_csv(p)
    rows = [dict(row) for row in rows if str(row.get("sport") or "football") == "football"]
    if not rows:
        raise FileNotFoundError("PM football universe is empty or missing")
    return rows


def load_pm_orderbooks(path: str | Path | None, data_dir: str | Path = "data") -> list[dict[str, Any]]:
    if path is None or str(path).strip().lower() in {"", "latest"}:
        return load_latest_orderbook_snapshots(data_dir, universe_profile="football_only")
    p = Path(path)
    if not p.exists():
        return []
    return _load_jsonl_or_csv(p)


def normalize_event_name(text: str) -> str:
    return normalize_text(str(text or ""), {})


def normalize_team_name(text: str, aliases: dict[str, str] | None = None) -> str:
    return _normalize_team_name(str(text or ""), aliases or {})


def compare_manual_vs_provider(
    manual_rows: list[dict[str, Any]],
    provider_rows: list[dict[str, Any]],
    *,
    aliases: dict[str, str] | None = None,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
    include_provider_only: bool = True,
) -> list[dict[str, Any]]:
    aliases = aliases or {}
    results: list[dict[str, Any]] = []
    provider_used: set[int] = set()
    for manual in manual_rows:
        scored = [_manual_provider_score(manual, provider, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes) for provider in provider_rows]
        plausible = [item for item in scored if item["event_similarity"] >= 0.55 or item["home_similarity"] >= 0.80 or item["away_similarity"] >= 0.80]
        if not plausible:
            results.append(_manual_provider_row(manual, None, {"match_status": "NO_PROVIDER_MATCH", "rejection_reason": "NO_PROVIDER_MATCH"}))
            continue
        plausible.sort(key=lambda item: (item["match_rank"], item["event_similarity"], item["outcome_match"]), reverse=True)
        best = plausible[0]
        tied = [item for item in plausible if item["match_rank"] == best["match_rank"] and abs(item["event_similarity"] - best["event_similarity"]) < 0.01]
        if len(tied) > 1 and not best["all_key_fields_match"]:
            best["match_status"] = "AMBIGUOUS_PROVIDER_MATCH"
            best["rejection_reason"] = "multiple provider rows have similar event confidence"
        provider_used.add(id(best["provider"]))
        results.append(_manual_provider_row(manual, best["provider"], best))

    if include_provider_only:
        for provider in provider_rows:
            if id(provider) not in provider_used:
                scored = [_manual_provider_score(manual, provider, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes) for manual in manual_rows]
                if scored and max(item["event_similarity"] for item in scored) >= 0.55:
                    continue
                results.append(_manual_provider_row(None, provider, {"match_status": "NO_MANUAL_MATCH", "rejection_reason": "NO_MANUAL_MATCH"}))
    return results


def compare_provider_vs_pm(
    provider_rows: list[dict[str, Any]],
    pm_markets: list[dict[str, Any]],
    pm_orderbooks: list[dict[str, Any]],
    *,
    aliases: dict[str, str] | None = None,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
    include_row_level: bool = True,
) -> list[dict[str, Any]]:
    aliases = aliases or {}
    groups = group_external_odds_rows(provider_rows)
    orderbook_by_market = _orderbook_quality_by_market(pm_orderbooks)
    rows: list[dict[str, Any]] = []
    for group in groups:
        scored = []
        for market in pm_markets:
            score = _fast_score_market_to_group(market, group, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes)
            event_similarity = _event_similarity_to_market(group, market, aliases)
            scored.append({"market": market, "group": group, "event_similarity": event_similarity, **score})
        scored.sort(key=lambda item: (float(item.get("final_match_score") or 0.0), float(item.get("event_similarity") or 0.0)), reverse=True)
        if include_row_level:
            candidates = scored[: min(8, len(scored))]
        else:
            candidates = scored[:1]
        if not candidates:
            rows.append(_provider_pm_row(group, None, {}, {}, "NO_PM_EVENT_MATCH", "NO_PM_EVENT_MATCH"))
            continue
        for item in candidates:
            market = item["market"]
            quality = orderbook_by_market.get(str(market.get("market_id") or ""), {})
            status, reason = _provider_pm_status(item, quality, group, pm_markets, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes)
            rows.append(_provider_pm_row(group, market, item, quality, status, reason))
            if not include_row_level:
                break
    return rows


def diagnose_matching_failures(
    manual_rows: list[dict[str, Any]],
    provider_rows: list[dict[str, Any]],
    pm_markets: list[dict[str, Any]],
    pm_orderbooks: list[dict[str, Any]],
    fair_value_rows: list[dict[str, Any]] | None = None,
    *,
    aliases: dict[str, str] | None = None,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
    include_row_level: bool = True,
) -> dict[str, Any]:
    aliases = aliases or {}
    manual_provider = compare_manual_vs_provider(manual_rows, provider_rows, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes)
    provider_pm = compare_provider_vs_pm(provider_rows, pm_markets, pm_orderbooks, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes, include_row_level=include_row_level)
    alias_rows = suggest_aliases(manual_rows, provider_rows, pm_markets, aliases=aliases)
    bookmaker_rows = bookmaker_coverage_diagnostics(provider_rows, provider_pm, aliases=aliases)
    metrics = diagnostics_metrics(manual_rows, provider_rows, pm_markets, pm_orderbooks, fair_value_rows or [], manual_provider, provider_pm, alias_rows, bookmaker_rows)
    return {"manual_vs_provider": manual_provider, "provider_vs_pm": provider_pm, "alias_suggestions": alias_rows, "bookmaker_coverage": bookmaker_rows, "metrics": metrics}


def suggest_aliases(
    manual_rows: list[dict[str, Any]],
    provider_rows: list[dict[str, Any]],
    pm_markets: list[dict[str, Any]],
    *,
    aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    aliases = aliases or {}
    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    provider_names = _team_names_from_odds(provider_rows) | _team_names_from_odds(manual_rows)
    pm_names = _team_names_from_pm(pm_markets)
    for raw_a in sorted(provider_names):
        norm_a = normalize_team_name(raw_a, aliases)
        if not norm_a:
            continue
        for raw_b in sorted(pm_names):
            norm_b = normalize_team_name(raw_b, aliases)
            if not norm_b or norm_a == norm_b:
                continue
            if len(norm_b) < 4 or _rival_alias_false_positive(norm_a, norm_b):
                continue
            similarity = _name_similarity(norm_a, norm_b)
            alias_target = COMMON_ALIAS_TARGETS.get(norm_a)
            alias_hit = alias_target and (alias_target == norm_b or alias_target in norm_b or norm_b in alias_target)
            if similarity < 0.72 and not alias_hit:
                continue
            key = (norm_a, norm_b)
            confidence = "high" if alias_hit or similarity >= 0.88 else "medium"
            candidates[key] = {
                "raw_name_a": raw_a,
                "raw_name_b": raw_b,
                "normalized": f"{norm_a} -> {norm_b}",
                "similarity": round(max(similarity, 0.90 if alias_hit else similarity), 4),
                "source": "provider_vs_pm",
                "suggested_alias_key": norm_a,
                "suggested_alias_value": norm_b,
                "confidence": confidence,
                "reason": "common football alias" if alias_hit else "high normalized name similarity",
                "recommended_action": "review_then_add_to_config_markets_yaml",
            }
    return sorted(candidates.values(), key=lambda row: (row["confidence"] == "high", float(row["similarity"])), reverse=True)


def build_diagnostics_report(
    *,
    manual_odds_csv: str | Path | None = None,
    provider_odds_csv: str | Path = "data/processed/external_odds/the_odds_api_football_odds_latest.csv",
    pm_markets: str | Path | None = "latest",
    pm_orderbooks: str | Path | None = "latest",
    fair_value_csv: str | Path | None = None,
    output_dir: str | Path | None = None,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
    alias_suggestions: bool = True,
    include_row_level: bool = True,
    config: EffectiveConfig | None = None,
    data_dir: str | Path = "data",
    command: str = "diagnose-football-provider-matching",
) -> dict[str, Any]:
    if config is None:
        from pm_sports.config import load_effective_config

        config = load_effective_config()
    data_dir = Path(data_dir)
    aliases = load_team_aliases()
    manual_rows = load_manual_odds_csv(manual_odds_csv)
    provider_path = _resolve_latest_path(provider_odds_csv, default=data_dir / "processed" / "external_odds" / "the_odds_api_football_odds_latest.csv")
    provider_rows = load_provider_odds_csv(provider_path)
    markets = load_pm_football_universe(pm_markets, data_dir=data_dir)
    orderbooks = load_pm_orderbooks(pm_orderbooks, data_dir=data_dir)
    fv_path = _resolve_optional_latest(fair_value_csv, data_dir / "processed" / "external_fair_value" / "external_fair_value_football_latest.csv")
    fair_rows = _load_csv(fv_path) if fv_path and fv_path.exists() else []
    filter_result = filter_pm_markets_for_provider_matching(markets, orderbooks, config, diagnostics_only=False)
    filtered_markets = filter_result["supported_markets"]
    result = diagnose_matching_failures(
        manual_rows,
        provider_rows,
        filtered_markets,
        orderbooks,
        fair_rows,
        aliases=aliases,
        max_time_diff_minutes=max_time_diff_minutes,
        include_row_level=include_row_level,
    )
    result["metrics"]["pm_markets_raw"] = len(markets)
    result["metrics"]["pm_universe_filter_summary"] = filter_result["summary"]
    if not alias_suggestions:
        result["alias_suggestions"] = []
        result["metrics"]["alias_suggestions_count"] = 0
    reports_dir = Path(output_dir) if output_dir else profile_reports_dir(data_dir, "football_only")
    paths = save_diagnostics_reports(
        result,
        reports_dir,
        config,
        provider_path=provider_path,
        manual_path=Path(manual_odds_csv) if manual_odds_csv else None,
        pm_markets=pm_markets,
        pm_orderbooks=pm_orderbooks,
        fair_value_path=fv_path,
        command=command,
        max_time_diff_minutes=max_time_diff_minutes,
        include_row_level=include_row_level,
    )
    result["paths"] = paths
    return result


def bookmaker_coverage_diagnostics(provider_rows: list[dict[str, Any]], provider_pm_rows: list[dict[str, Any]], *, aliases: dict[str, str] | None = None) -> list[dict[str, Any]]:
    groups = group_external_odds_rows(provider_rows)
    groups_by_book: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for group in groups:
        key = str(group.get("rows", [{}])[0].get("bookmaker_key") or group.get("bookmaker") or group.get("group_bookmaker") or "")
        groups_by_book[key].append(group)
    matched_events_by_book: dict[str, set[str]] = defaultdict(set)
    potential_by_book: Counter[str] = Counter()
    for row in provider_pm_rows:
        book = str(row.get("bookmaker_key") or "")
        status = str(row.get("diagnostic_status") or "")
        if status in {"WOULD_MATCH_HIGH_CONFIDENCE", "NAME_ALIAS_NEEDED", "PM_BOOK_NOT_EXECUTABLE", "TIME_MISMATCH", "LINE_MISMATCH", "OUTCOME_MISMATCH"}:
            potential_by_book[book] += 1
        if status == "WOULD_MATCH_HIGH_CONFIDENCE":
            matched_events_by_book[book].add(str(row.get("provider_event_name") or ""))
    rows: list[dict[str, Any]] = []
    for book, book_groups in sorted(groups_by_book.items()):
        event_names = {str(group.get("event_name") or "") for group in book_groups}
        overrounds = [_group_overround(group) for group in book_groups]
        overrounds = [value for value in overrounds if value is not None]
        h2h = [group for group in book_groups if normalize_external_market_type(str(group.get("market_type") or "")) == "match_winner"]
        totals = [group for group in book_groups if normalize_external_market_type(str(group.get("market_type") or "")) == "over_under"]
        valid_groups = [group for group in book_groups if not str(group.get("warning") or "").strip()]
        avg_overround = sum(overrounds) / len(overrounds) if overrounds else None
        coverage_score = len(matched_events_by_book[book]) * 2.0 + potential_by_book[book] * 0.25 + len(valid_groups) * 0.05 - ((avg_overround or 0.0) * 2.0)
        first = book_groups[0].get("rows", [{}])[0] if book_groups else {}
        rows.append(
            {
                "bookmaker_key": book,
                "bookmaker": first.get("bookmaker", book),
                "provider_events": len(event_names),
                "valid_groups": len(valid_groups),
                "h2h_groups": len(h2h),
                "totals_groups": len(totals),
                "avg_overround": round(avg_overround, 6) if avg_overround is not None else "",
                "max_overround": round(max(overrounds), 6) if overrounds else "",
                "events_matched_to_pm": len(matched_events_by_book[book]),
                "potential_pm_matches": int(potential_by_book[book]),
                "coverage_score": round(coverage_score, 4),
            }
        )
    ranked = sorted(rows, key=lambda row: float(row.get("coverage_score") or 0.0), reverse=True)
    observed_rank = {row["bookmaker_key"]: idx for idx, row in enumerate(ranked, start=1)}
    for row in rows:
        row["priority_rank"] = ""
        row["observed_rank"] = observed_rank.get(row["bookmaker_key"], "")
        row["recommendation"] = "candidate_priority" if int(row.get("observed_rank") or 999) <= 5 else "monitor"
    return sorted(rows, key=lambda row: int(row.get("observed_rank") or 999))


def diagnostics_metrics(
    manual_rows: list[dict[str, Any]],
    provider_rows: list[dict[str, Any]],
    pm_markets: list[dict[str, Any]],
    pm_orderbooks: list[dict[str, Any]],
    fair_value_rows: list[dict[str, Any]],
    manual_provider_rows: list[dict[str, Any]],
    provider_pm_rows: list[dict[str, Any]],
    alias_rows: list[dict[str, Any]],
    bookmaker_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    mp_status = Counter(str(row.get("match_status") or "") for row in manual_provider_rows)
    pp_status = Counter(str(row.get("diagnostic_status") or "") for row in provider_pm_rows)
    pp_reason = Counter(str(row.get("diagnostic_reason") or "") for row in provider_pm_rows)
    manual_events = {normalize_event_name(str(row.get("event_name") or "")) for row in manual_rows if row.get("event_name")}
    provider_events = {normalize_event_name(str(row.get("event_name") or "")) for row in provider_rows if row.get("event_name")}
    pm_events = {_pm_event_identity(market) for market in pm_markets if _pm_event_identity(market)}
    high_like = sum(1 for row in provider_pm_rows if row.get("diagnostic_status") == "WOULD_MATCH_HIGH_CONFIDENCE")
    potential = sum(1 for row in provider_pm_rows if row.get("diagnostic_status") not in {"NO_PM_EVENT_MATCH", "UNSUPPORTED_PM_MARKET_TYPE"})
    return {
        "manual_rows": len(manual_rows),
        "provider_rows": len(provider_rows),
        "pm_markets": len(pm_markets),
        "pm_orderbooks": len(pm_orderbooks),
        "manual_events": len(manual_events),
        "provider_events": len(provider_events),
        "pm_events": len(pm_events),
        "manual_provider_matched_events": len(manual_events & provider_events),
        "provider_pm_potential_matches": potential,
        "provider_pm_high_confidence_like": high_like,
        "dominant_rejection_reasons": dict(pp_reason.most_common(10)),
        "manual_provider_status_counts": dict(mp_status),
        "provider_pm_status_counts": dict(pp_status),
        "alias_suggestions_count": len(alias_rows),
        "time_mismatch_count": pp_status.get("TIME_MISMATCH", 0) + mp_status.get("TIME_MISMATCH", 0),
        "line_mismatch_count": pp_status.get("LINE_MISMATCH", 0) + mp_status.get("LINE_MISMATCH", 0),
        "market_type_mismatch_count": pp_status.get("MARKET_TYPE_MISMATCH", 0) + pp_status.get("NO_PM_MARKET_TYPE_MATCH", 0) + mp_status.get("MARKET_TYPE_MISMATCH", 0),
        "bookmaker_coverage_summary": bookmaker_rows,
        "fair_value_rows": len(fair_value_rows),
        "fair_value_high_confidence_matches": sum(1 for row in fair_value_rows if row.get("match_decision") == "MATCH_HIGH_CONFIDENCE" or row.get("match_confidence") == "high"),
        "fair_value_research_candidates": sum(1 for row in fair_value_rows if _truthy(row.get("candidate")) or _truthy(row.get("candidate_buy")) or _truthy(row.get("candidate_sell"))),
    }


def save_diagnostics_reports(
    result: dict[str, Any],
    reports_dir: Path,
    config: EffectiveConfig,
    *,
    provider_path: Path,
    manual_path: Path | None,
    pm_markets: str | Path | None,
    pm_orderbooks: str | Path | None,
    fair_value_path: Path | None,
    command: str,
    max_time_diff_minutes: int,
    include_row_level: bool,
) -> dict[str, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manual_csv = reports_dir / f"football_manual_vs_provider_{stamp}.csv"
    manual_md = reports_dir / f"football_manual_vs_provider_{stamp}.md"
    provider_csv = reports_dir / f"football_provider_vs_pm_diagnostics_{stamp}.csv"
    provider_md = reports_dir / f"football_provider_vs_pm_diagnostics_{stamp}.md"
    aliases_csv = reports_dir / f"football_alias_suggestions_{stamp}.csv"
    meta_json = reports_dir / f"football_provider_matching_diagnostics_{stamp}.meta.json"
    _write_csv(manual_csv, result["manual_vs_provider"], MANUAL_VS_PROVIDER_COLUMNS)
    _write_csv(provider_csv, result["provider_vs_pm"], PROVIDER_VS_PM_COLUMNS)
    _write_csv(aliases_csv, result["alias_suggestions"], ALIAS_COLUMNS)
    manual_md.write_text(_render_manual_provider_markdown(result), encoding="utf-8")
    provider_md.write_text(_render_provider_pm_markdown(result), encoding="utf-8")
    provider_meta = _safe_meta(artifact_metadata_path(provider_path))
    meta_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "metrics": result["metrics"],
        "manual_odds_csv": str(manual_path) if manual_path else None,
        "provider_odds_csv": str(provider_path),
        "pm_markets": str(pm_markets),
        "pm_orderbooks": str(pm_orderbooks),
        "fair_value_csv": str(fair_value_path) if fair_value_path else None,
        "provider_mode": provider_meta.get("provider_mode") or (provider_meta.get("parameters") or {}).get("provider_mode") or "",
        "paper_mode": bool(config.paper_mode),
        "live_trading_enabled": bool(config.live_trading_enabled),
        "safety_flags": safety_flags(config),
    }
    meta_json.write_text(json.dumps(meta_payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    run_meta = {
        "generated_at": meta_payload["generated_at"],
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored manual odds CSV", "stored provider odds CSV", "stored football universe/orderbooks/fair value"],
        "command": command,
        "parameters": {
            "manual_odds_csv": str(manual_path) if manual_path else None,
            "provider_odds_csv": str(provider_path),
            "pm_markets": str(pm_markets),
            "pm_orderbooks": str(pm_orderbooks),
            "fair_value_csv": str(fair_value_path) if fair_value_path else None,
            "max_time_diff_minutes": max_time_diff_minutes,
            "include_row_level": include_row_level,
        },
        "universe_profile": "football_only",
        "filters_applied": {"football_only": True},
        "errors": [],
    }
    return {
        "manual_vs_provider_csv": manual_csv,
        "manual_vs_provider_markdown": manual_md,
        "provider_vs_pm_csv": provider_csv,
        "provider_vs_pm_markdown": provider_md,
        "alias_suggestions_csv": aliases_csv,
        "meta_json": meta_json,
        "manual_vs_provider_csv_meta": write_artifact_metadata(manual_csv, row_count=len(result["manual_vs_provider"]), run_meta=run_meta),
        "manual_vs_provider_markdown_meta": write_artifact_metadata(manual_md, row_count=len(result["manual_vs_provider"]), run_meta=run_meta),
        "provider_vs_pm_csv_meta": write_artifact_metadata(provider_csv, row_count=len(result["provider_vs_pm"]), run_meta=run_meta),
        "provider_vs_pm_markdown_meta": write_artifact_metadata(provider_md, row_count=len(result["provider_vs_pm"]), run_meta=run_meta),
        "alias_suggestions_csv_meta": write_artifact_metadata(aliases_csv, row_count=len(result["alias_suggestions"]), run_meta=run_meta),
    }


def safety_flags(config: EffectiveConfig) -> dict[str, Any]:
    return {
        "paper_mode": bool(config.paper_mode),
        "live_trading_enabled": bool(config.live_trading_enabled),
        "read_only_analysis": True,
        "polymarket_authenticated_endpoints": False,
        "orders_enabled": False,
        "wallet_required": False,
        "api_key_material_in_reports": False,
    }


def _canonical_odds_row(row: Mapping[str, Any], *, source_kind: str) -> dict[str, Any]:
    out = dict(row)
    out["market_type"] = normalize_external_market_type(str(out.get("market_type") or out.get("external_market_type") or ""))
    out["outcome"] = str(out.get("outcome") or out.get("external_outcome") or "")
    out["event_name"] = str(out.get("event_name") or out.get("external_event_name") or "")
    out["bookmaker_key"] = str(out.get("bookmaker_key") or out.get("group_bookmaker") or out.get("bookmaker") or "").strip().lower().replace(" ", "_")
    out["source_kind"] = source_kind
    return out


def _manual_provider_score(manual: Mapping[str, Any], provider: Mapping[str, Any], *, aliases: dict[str, str], max_time_diff_minutes: int) -> dict[str, Any]:
    event_sim = _event_similarity_odds(manual, provider, aliases)
    home_sim = _name_similarity(normalize_team_name(str(manual.get("home_team") or ""), aliases), normalize_team_name(str(provider.get("home_team") or ""), aliases))
    away_sim = _name_similarity(normalize_team_name(str(manual.get("away_team") or ""), aliases), normalize_team_name(str(provider.get("away_team") or ""), aliases))
    time_diff = _time_diff_minutes(manual.get("start_time"), provider.get("start_time"))
    market_match = normalize_external_market_type(str(manual.get("market_type") or "")) == normalize_external_market_type(str(provider.get("market_type") or ""))
    outcome_match = _outcome_match(str(manual.get("outcome") or ""), str(provider.get("outcome") or ""), aliases=aliases)
    line_match = _line_match(manual.get("line"), provider.get("line"), market_type=str(manual.get("market_type") or provider.get("market_type") or ""))
    time_match = time_diff is None or time_diff <= max_time_diff_minutes
    event_match = event_sim >= 0.84 or (home_sim >= 0.88 and away_sim >= 0.88)
    if not event_match:
        status, reason = "NO_PROVIDER_MATCH", "event/name similarity below threshold"
    elif not market_match:
        status, reason = "MARKET_TYPE_MISMATCH", "market type differs"
    elif not outcome_match:
        status, reason = "OUTCOME_MISMATCH", "outcome differs"
    elif not line_match:
        status, reason = "LINE_MISMATCH", "line differs"
    elif not time_match:
        status, reason = "TIME_MISMATCH", "start time outside threshold"
    elif event_sim >= 0.98 and time_match:
        status, reason = "EXACT_MATCH", "event/market/outcome/line/time match"
    else:
        status, reason = "FUZZY_EVENT_MATCH", "event matched through fuzzy normalization"
    all_key_fields_match = status in {"EXACT_MATCH", "FUZZY_EVENT_MATCH"}
    rank = (event_sim * 4) + float(market_match) + float(outcome_match) + float(line_match) + float(time_match)
    return {
        "provider": provider,
        "event_similarity": round(event_sim, 4),
        "home_similarity": round(home_sim, 4),
        "away_similarity": round(away_sim, 4),
        "time_diff_minutes": round(time_diff, 2) if time_diff is not None else "",
        "event_match": event_match,
        "time_match": time_match,
        "market_type_match": market_match,
        "outcome_match": outcome_match,
        "line_match": line_match,
        "match_status": status,
        "rejection_reason": reason,
        "all_key_fields_match": all_key_fields_match,
        "match_rank": rank,
    }


def _manual_provider_row(manual: Mapping[str, Any] | None, provider: Mapping[str, Any] | None, score: Mapping[str, Any]) -> dict[str, Any]:
    manual = manual or {}
    provider = provider or {}
    return {
        "manual_event_name": manual.get("event_name", ""),
        "manual_home_team": manual.get("home_team", ""),
        "manual_away_team": manual.get("away_team", ""),
        "manual_start_time": manual.get("start_time", ""),
        "manual_market_type": manual.get("market_type", ""),
        "manual_outcome": manual.get("outcome", ""),
        "manual_line": manual.get("line", ""),
        "provider_event_name": provider.get("event_name", ""),
        "provider_home_team": provider.get("home_team", ""),
        "provider_away_team": provider.get("away_team", ""),
        "provider_start_time": provider.get("start_time", ""),
        "provider_market_type": provider.get("market_type", ""),
        "provider_outcome": provider.get("outcome", ""),
        "provider_line": provider.get("line", ""),
        "provider_bookmaker": provider.get("bookmaker", ""),
        "bookmaker_key": provider.get("bookmaker_key", ""),
        "event_similarity": score.get("event_similarity", ""),
        "home_similarity": score.get("home_similarity", ""),
        "away_similarity": score.get("away_similarity", ""),
        "time_diff_minutes": score.get("time_diff_minutes", ""),
        "event_match": score.get("event_match", ""),
        "time_match": score.get("time_match", ""),
        "market_type_match": score.get("market_type_match", ""),
        "outcome_match": score.get("outcome_match", ""),
        "line_match": score.get("line_match", ""),
        "match_status": score.get("match_status", ""),
        "rejection_reason": score.get("rejection_reason", ""),
    }


def _fast_score_market_to_group(
    market: Mapping[str, Any],
    group: Mapping[str, Any],
    *,
    aliases: dict[str, str],
    max_time_diff_minutes: int,
) -> dict[str, Any]:
    event_similarity = _event_similarity_to_market(group, market, aliases)
    resolved = resolve_pm_event_time(dict(market))
    team_score = 1.0 if event_similarity >= 0.90 else 0.55 if event_similarity >= 0.55 else 0.0
    time_diff = _time_diff_minutes(resolved.time_value, group.get("start_time"))
    time_rejected = time_diff is not None and time_diff > max_time_diff_minutes
    if time_diff is None:
        time_score = 0.0
    elif time_diff <= 120:
        time_score = 1.0
    elif not time_rejected:
        time_score = 0.75
    else:
        time_score = 0.0
    pm_type = normalize_external_market_type(str(market.get("market_type") or ""))
    provider_type = normalize_external_market_type(str(group.get("market_type") or ""))
    if pm_type == provider_type or (pm_type == "draw" and provider_type == "match_winner"):
        type_score = 1.0
    elif pm_type in {"spread", "handicap"} and provider_type in {"spread", "handicap"}:
        type_score = 1.0
    else:
        type_score = 0.0
    line_score = 1.0
    if pm_type == "over_under" or provider_type == "over_under":
        pm_line = _float_or_none(_extract_pm_line(market))
        provider_line = _float_or_none(group.get("line"))
        line_score = 1.0 if pm_line is not None and provider_line is not None and abs(pm_line - provider_line) <= 0.01 else 0.0
    outcome_score = _pm_provider_outcome_score(market, group, aliases)
    final = min(1.0, team_score * 0.35 + time_score * 0.20 + type_score * 0.25 + outcome_score * 0.17 + line_score * 0.03)
    if type_score <= 0:
        decision = "REJECT_MARKET_TYPE_MISMATCH"
    elif line_score <= 0:
        decision = "REJECT_OVER_UNDER_LINE_MISMATCH"
    elif time_rejected:
        decision = "REJECT_TIME_MISMATCH"
    elif outcome_score <= 0:
        decision = "REJECT_OUTCOME_MISMATCH"
    elif final >= 0.85 and team_score >= 0.55 and type_score >= 1.0 and outcome_score >= 0.75 and (time_score >= 0.75 or time_diff is None):
        decision = "MATCH_HIGH_CONFIDENCE"
    elif final >= 0.70:
        decision = "MATCH_MEDIUM_CONFIDENCE"
    elif final >= 0.60:
        decision = "MATCH_LOW_CONFIDENCE"
    else:
        decision = "REJECT_LOW_SCORE"
    return {
        "team_match_score": round(team_score, 4),
        "time_match_score": round(time_score, 4),
        "market_type_match_score": round(type_score, 4),
        "outcome_match_score": round(outcome_score, 4),
        "line_match_score": round(line_score, 4),
        "final_match_score": round(final, 4),
        "time_diff_minutes": round(time_diff, 2) if time_diff is not None else None,
        "pm_time_used": resolved.time_value,
        "pm_time_source": resolved.time_source,
        "provider_start_time": group.get("start_time", ""),
        "time_alignment_status": "TIME_REJECTED" if time_rejected else "TIME_MATCH" if time_diff is not None else "TIME_UNKNOWN",
        "decision": decision,
    }


def _pm_provider_outcome_score(market: Mapping[str, Any], group: Mapping[str, Any], aliases: dict[str, str]) -> float:
    pm_type = normalize_external_market_type(str(market.get("market_type") or ""))
    provider_type = normalize_external_market_type(str(group.get("market_type") or ""))
    provider_outcomes = [normalize_team_name(str(row.get("outcome") or ""), aliases) for row in group.get("rows", []) or []]
    question = normalize_text(str(market.get("question") or ""), aliases)
    if pm_type == "draw" and provider_type == "match_winner":
        return 1.0 if "draw" in provider_outcomes else 0.0
    if pm_type == "over_under" and provider_type == "over_under":
        if "over" in question and "over" in provider_outcomes:
            return 1.0
        if "under" in question and "under" in provider_outcomes:
            return 1.0
        return 0.70 if {"over", "under"} <= set(provider_outcomes) else 0.0
    for outcome in provider_outcomes:
        if outcome and _contains_word(question, outcome):
            return 1.0
    pm_outcomes = {normalize_team_name(str(value), aliases) for value in _coerce_list(market.get("outcomes"))}
    return 0.75 if set(provider_outcomes) & pm_outcomes else 0.0


def _provider_pm_status(
    item: Mapping[str, Any],
    quality: Mapping[str, Any],
    group: Mapping[str, Any],
    pm_markets: list[dict[str, Any]],
    *,
    aliases: dict[str, str],
    max_time_diff_minutes: int,
) -> tuple[str, str]:
    market = item.get("market") or {}
    pm_type = normalize_external_market_type(str(market.get("market_type") or ""))
    if pm_type not in SUPPORTED_PM_MARKET_TYPES:
        return "UNSUPPORTED_PM_MARKET_TYPE", f"unsupported PM market type: {pm_type}"
    decision = str(item.get("decision") or "")
    event_similarity = float(item.get("event_similarity") or 0.0)
    if event_similarity < 0.42 and float(item.get("team_match_score") or 0.0) <= 0.0:
        return "NO_PM_EVENT_MATCH", "no PM event name/team candidate above threshold"
    if _alias_needed(group, market, aliases):
        return "NAME_ALIAS_NEEDED", "team names appear semantically related but alias is missing"
    if float(item.get("market_type_match_score") or 0.0) <= 0.0:
        same_event_markets = [m for m in pm_markets if _event_similarity_to_market(group, m, aliases) >= 0.55]
        has_same_type = any(normalize_external_market_type(str(m.get("market_type") or "")) == normalize_external_market_type(str(group.get("market_type") or "")) for m in same_event_markets)
        return ("MARKET_TYPE_MISMATCH", "best PM event has different market type") if has_same_type else ("NO_PM_MARKET_TYPE_MATCH", "PM event exists but not provider market type")
    if float(item.get("line_match_score") or 0.0) <= 0.0:
        return "LINE_MISMATCH", "O/U or spread line differs/missing"
    if str(decision) == "REJECT_TIME_MISMATCH" or (item.get("time_diff_minutes") not in (None, "") and float(item.get("time_diff_minutes") or 0.0) > max_time_diff_minutes):
        return "TIME_MISMATCH", "start time outside threshold"
    if float(item.get("outcome_match_score") or 0.0) <= 0.0:
        return "OUTCOME_MISMATCH", "provider outcomes do not map to PM market outcomes/question"
    ambiguous_count = 0
    if str(decision).startswith("MATCH_"):
        ambiguous_count = 1
    if ambiguous_count > 1:
        return "AMBIGUOUS_PM_MATCH", "multiple PM matches with similar confidence"
    if not _truthy(quality.get("has_bid")) or not _truthy(quality.get("has_ask")):
        return "PM_BOOK_NOT_EXECUTABLE", "matching market has no executable bid/ask in stored orderbook"
    if str(decision) == "MATCH_HIGH_CONFIDENCE" or float(item.get("final_match_score") or 0.0) >= 0.85:
        return "WOULD_MATCH_HIGH_CONFIDENCE", "current diagnostics would score high confidence"
    if str(decision) == "REJECT_TIME_MISMATCH":
        return "TIME_MISMATCH", "start time outside threshold"
    if str(decision) == "REJECT_OUTCOME_MISMATCH":
        return "OUTCOME_MISMATCH", "outcome mapping failed"
    return "MARKET_TYPE_MISMATCH" if float(item.get("market_type_match_score") or 0.0) <= 0.0 else "PM_BOOK_NOT_EXECUTABLE", f"not high confidence: {decision}"


def _provider_pm_row(group: Mapping[str, Any], market: Mapping[str, Any] | None, item: Mapping[str, Any], quality: Mapping[str, Any], status: str, reason: str) -> dict[str, Any]:
    market = market or {}
    resolved = resolve_pm_event_time(dict(market))
    rows = group.get("rows") or []
    first = rows[0] if rows else {}
    return {
        "provider_event_name": group.get("event_name", ""),
        "provider_home_team": group.get("home_team", ""),
        "provider_away_team": group.get("away_team", ""),
        "provider_start_time": group.get("start_time", ""),
        "provider_market_type": group.get("market_type", ""),
        "provider_outcomes": ",".join(sorted({str(row.get("outcome") or "") for row in rows if row.get("outcome")})),
        "provider_line": group.get("line", ""),
        "provider_bookmaker": group.get("bookmaker", ""),
        "bookmaker_key": first.get("bookmaker_key") or first.get("group_bookmaker") or group.get("bookmaker", ""),
        "external_group_id": first.get("external_group_id") or group.get("group_key", ""),
        "pm_question": market.get("question", ""),
        "pm_market_id": market.get("market_id", ""),
        "pm_event_id": market.get("event_id", ""),
        "pm_start_time": market.get("start_time", ""),
        "pm_time_used": item.get("pm_time_used") or resolved.time_value,
        "pm_time_source": item.get("pm_time_source") or resolved.time_source,
        "pm_market_type": market.get("market_type", ""),
        "pm_line": _extract_pm_line(market),
        "pm_outcomes": ",".join(str(x) for x in _coerce_list(market.get("outcomes"))),
        "pm_enable_order_book": market.get("enable_order_book", ""),
        "pm_book_has_bid": quality.get("has_bid", ""),
        "pm_book_has_ask": quality.get("has_ask", ""),
        "pm_book_spread": quality.get("spread", ""),
        "pm_book_depth_top": quality.get("depth_top", ""),
        "event_similarity": round(float(item.get("event_similarity") or 0.0), 4) if item else "",
        "team_match_score": item.get("team_match_score", ""),
        "time_match_score": item.get("time_match_score", ""),
        "market_type_match_score": item.get("market_type_match_score", ""),
        "outcome_match_score": item.get("outcome_match_score", ""),
        "line_match_score": item.get("line_match_score", ""),
        "final_match_score": item.get("final_match_score", ""),
        "time_diff_minutes": item.get("time_diff_minutes", ""),
        "time_alignment_status": item.get("time_alignment_status", ""),
        "book_quality": _book_quality_label(quality),
        "diagnostic_status": status,
        "diagnostic_reason": reason,
    }


def _render_manual_provider_markdown(result: Mapping[str, Any]) -> str:
    rows = list(result.get("manual_vs_provider") or [])
    metrics = result.get("metrics") or {}
    return "\n".join(
        [
            "# Football manual vs provider diagnostics",
            "",
            "## Summary",
            f"- manual_rows: {metrics.get('manual_rows')}",
            f"- provider_rows: {metrics.get('provider_rows')}",
            f"- manual_provider_matched_events: {metrics.get('manual_provider_matched_events')}",
            f"- status_counts: {metrics.get('manual_provider_status_counts')}",
            "",
            "## Time alignment diagnostics",
            _markdown_table(_time_diagnostics(rows, status_key="match_status"), ["bucket", "rows"]),
            "",
            "## O/U line diagnostics",
            _markdown_table(_line_diagnostics(rows, status_key="match_status"), ["status", "rows"]),
            "",
            "## Sample rows",
            _markdown_table(rows[:25], ["manual_event_name", "provider_event_name", "manual_market_type", "provider_market_type", "manual_outcome", "provider_outcome", "manual_line", "provider_line", "event_similarity", "time_diff_minutes", "match_status", "rejection_reason"]),
            "",
            "Safety: diagnostics/reporting only; no trading, no orders, no wallet, no authenticated Polymarket endpoints.",
            "",
        ]
    )


def _render_provider_pm_markdown(result: Mapping[str, Any]) -> str:
    rows = list(result.get("provider_vs_pm") or [])
    aliases = list(result.get("alias_suggestions") or [])
    bookmaker_rows = list(result.get("bookmaker_coverage") or [])
    metrics = result.get("metrics") or {}
    return "\n".join(
        [
            "# Football provider vs PM matching diagnostics",
            "",
            "## Summary",
            *[f"- {key}: {value}" for key, value in metrics.items() if key != "bookmaker_coverage_summary"],
            "",
            "## Provider vs PM status sample",
            _markdown_table(rows[:40], ["provider_event_name", "provider_market_type", "provider_line", "provider_bookmaker", "pm_question", "event_similarity", "time_diff_minutes", "diagnostic_status", "diagnostic_reason"]),
            "",
            "## Time alignment diagnostics",
            _markdown_table(_time_diagnostics(rows, status_key="diagnostic_status"), ["bucket", "rows"]),
            "",
            "## O/U line diagnostics",
            _markdown_table(_line_diagnostics(rows, status_key="diagnostic_status"), ["status", "rows"]),
            "",
            "## Bookmaker coverage diagnostics",
            _markdown_table(bookmaker_rows, BOOKMAKER_COVERAGE_COLUMNS),
            "",
            "## Suggested aliases",
            _markdown_table(aliases[:50], ALIAS_COLUMNS),
            "",
            "### Suggested config/markets.yaml snippet",
            "```yaml",
            "markets:",
            "  football_aliases:",
            *_alias_yaml_lines(aliases[:20]),
            "```",
            "",
            "Safety: diagnostics/reporting only; no trading, no orders, no wallet, no authenticated Polymarket endpoints.",
            "",
        ]
    )


def _alias_yaml_lines(alias_rows: list[dict[str, Any]]) -> list[str]:
    if not alias_rows:
        return ["    # no alias suggestions"]
    return [f"    {json.dumps(row['suggested_alias_key'])}: {json.dumps(row['suggested_alias_value'])}" for row in alias_rows]


def _event_similarity_odds(a: Mapping[str, Any], b: Mapping[str, Any], aliases: dict[str, str]) -> float:
    event_a = normalize_text(str(a.get("event_name") or ""), aliases)
    event_b = normalize_text(str(b.get("event_name") or ""), aliases)
    event_score = _name_similarity(event_a, event_b)
    home_score = _name_similarity(normalize_team_name(str(a.get("home_team") or ""), aliases), normalize_team_name(str(b.get("home_team") or ""), aliases))
    away_score = _name_similarity(normalize_team_name(str(a.get("away_team") or ""), aliases), normalize_team_name(str(b.get("away_team") or ""), aliases))
    return max(event_score, (home_score + away_score) / 2.0 if home_score or away_score else 0.0)


def _event_similarity_to_market(group: Mapping[str, Any], market: Mapping[str, Any], aliases: dict[str, str]) -> float:
    # Keep this intentionally short. Raw PM descriptions can be very large and
    # diagnostics score many provider groups against many PM markets.
    pm_text = normalize_text(" ".join(str(market.get(key) or "") for key in ("question", "slug", "event_slug")), aliases)
    event = normalize_text(str(group.get("event_name") or ""), aliases)
    home = normalize_team_name(str(group.get("home_team") or ""), aliases)
    away = normalize_team_name(str(group.get("away_team") or ""), aliases)
    scores = [_name_similarity(event, pm_text)]
    if home:
        scores.append(1.0 if _contains_word(pm_text, home) else _best_token_window_similarity(home, pm_text))
    if away:
        scores.append(1.0 if _contains_word(pm_text, away) else _best_token_window_similarity(away, pm_text))
    if home and away and _contains_word(pm_text, home) and _contains_word(pm_text, away):
        scores.append(1.0)
    return max(scores) if scores else 0.0


def _alias_needed(group: Mapping[str, Any], market: Mapping[str, Any], aliases: dict[str, str]) -> bool:
    pm_names = _team_names_from_pm([dict(market)])
    for provider_name in [str(group.get("home_team") or ""), str(group.get("away_team") or "")]:
        norm = normalize_team_name(provider_name, aliases)
        target = COMMON_ALIAS_TARGETS.get(norm)
        if target and any(target == normalize_team_name(pm_name, aliases) or target in normalize_team_name(pm_name, aliases) for pm_name in pm_names):
            return True
        for pm_name in pm_names:
            pm_norm = normalize_team_name(pm_name, aliases)
            if norm and pm_norm and (_contains_word(pm_norm, norm) or _contains_word(norm, pm_norm)):
                continue
            if norm and pm_norm and norm != pm_norm and _name_similarity(norm, pm_norm) >= 0.78:
                return True
    return False


def _name_similarity(a: str, b: str) -> float:
    a = str(a or "").strip()
    b = str(b or "").strip()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if _contains_word(a, b) or _contains_word(b, a):
        return 0.92
    tokens_a = set(a.split())
    tokens_b = set(b.split())
    jaccard = len(tokens_a & tokens_b) / max(1, len(tokens_a | tokens_b))
    return max(jaccard, SequenceMatcher(None, a, b).ratio())


def _rival_alias_false_positive(a: str, b: str) -> bool:
    pairs = (("manchester united", "manchester city"), ("man united", "man city"))
    return any({a, b} == set(pair) for pair in pairs) or ("united" in a and "city" in b and "manchester" in a and "manchester" in b) or ("city" in a and "united" in b and "manchester" in a and "manchester" in b)


def _best_token_window_similarity(needle: str, haystack: str) -> float:
    tokens = haystack.split()
    n = max(1, len(needle.split()))
    best = 0.0
    for size in range(max(1, n - 1), n + 2):
        for idx in range(0, max(0, len(tokens) - size + 1)):
            best = max(best, _name_similarity(needle, " ".join(tokens[idx : idx + size])))
    return best


def _contains_word(text: str, needle: str) -> bool:
    text = f" {text} "
    needle = f" {needle} "
    return needle in text


def _outcome_match(a: str, b: str, *, aliases: dict[str, str]) -> bool:
    norm_a = normalize_team_name(a, aliases)
    norm_b = normalize_team_name(b, aliases)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if {norm_a, norm_b} <= {"draw", "tie", "x"}:
        return True
    return _name_similarity(norm_a, norm_b) >= 0.90


def _line_match(a: Any, b: Any, *, market_type: str) -> bool:
    if normalize_external_market_type(market_type) != "over_under":
        return True
    fa = _float_or_none(a)
    fb = _float_or_none(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) <= 0.01


def _time_diff_minutes(a: Any, b: Any) -> float | None:
    da = parse_datetime(a)
    db = parse_datetime(b)
    if da is None or db is None:
        return None
    return abs((da - db).total_seconds()) / 60.0


def _orderbook_quality_by_market(orderbooks: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in orderbooks:
        grouped[str(row.get("market_id") or "")].append(row)
    out: dict[str, dict[str, Any]] = {}
    for market_id, rows in grouped.items():
        spreads = [_float_or_none(row.get("spread")) for row in rows]
        depths = [_float_or_none(row.get("depth_top")) for row in rows]
        out[market_id] = {
            "has_bid": any(_truthy(row.get("has_bid")) for row in rows),
            "has_ask": any(_truthy(row.get("has_ask")) for row in rows),
            "spread": min([x for x in spreads if x is not None], default=""),
            "depth_top": max([x for x in depths if x is not None], default=""),
        }
    return out


def _book_quality_label(quality: Mapping[str, Any]) -> str:
    if not quality:
        return "NO_ORDERBOOK"
    if _truthy(quality.get("has_bid")) and _truthy(quality.get("has_ask")):
        return "EXECUTABLE_BID_ASK"
    if _truthy(quality.get("has_bid")):
        return "BID_ONLY"
    if _truthy(quality.get("has_ask")):
        return "ASK_ONLY"
    return "NO_BID_ASK"


def _team_names_from_odds(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    names: set[str] = set()
    for row in rows:
        for key in ("home_team", "away_team", "outcome", "external_outcome"):
            value = str(row.get(key) or "").strip()
            if value and value.lower() not in {"over", "under", "draw", "yes", "no"}:
                names.add(value)
    return names


def _team_names_from_pm(markets: Iterable[Mapping[str, Any]]) -> set[str]:
    names: set[str] = set()
    for market in markets:
        teams = (((market.get("raw_json") or {}).get("event") or {}).get("teams") or []) if isinstance(market.get("raw_json"), dict) else []
        for team in teams:
            if isinstance(team, Mapping):
                for key in ("name", "alias"):
                    if team.get(key):
                        candidate = _clean_pm_team_candidate(str(team[key]))
                        if candidate:
                            names.add(candidate)
        raw = market.get("raw_json") if isinstance(market.get("raw_json"), dict) else {}
        event = raw.get("event") if isinstance(raw.get("event"), dict) else {}
        if event.get("title"):
            for chunk in str(event.get("title")).replace(" vs. ", " vs ").split(" vs "):
                candidate = _clean_pm_team_candidate(chunk)
                if candidate and len(candidate) <= 40:
                    names.add(candidate)
        question = str(market.get("question") or "")
        import re

        simple_win = re.search(r"^Will\s+(.+?)\s+win\b", question, re.I)
        if simple_win:
            name = re.sub(r"\b(FC|AFC|CF|SC)\b", "", simple_win.group(1), flags=re.I).strip()
            if name and len(name) <= 40:
                names.add(name)
        for pattern in (
            r"^Will\\s+(.+?)\\s+(?:FC|AFC)?\\s*win\\b",
            r"^Will\\s+(.+?)\\s+leading at halftime\\b",
            r"^(.+?)\\s+vs\\.\\s+(.+?):\\s+O/U\\b",
            r"^(.+?)\\s+vs\\s+(.+?):\\s+O/U\\b",
        ):
            match = re.search(pattern, question, re.I)
            if match:
                for group in match.groups():
                    candidate = _clean_pm_team_candidate(group)
                    if candidate and len(candidate) <= 40:
                        names.add(candidate)
    return {name for name in names if name}


def _clean_pm_team_candidate(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.split(" - ", 1)[0].strip()
    lowered = text.lower()
    if any(phrase in lowered for phrase in ("exact score", "halftime result", "more markets", "both teams", "o/u")):
        return ""
    return text


def _pm_event_identity(market: Mapping[str, Any]) -> str:
    raw = market.get("raw_json") if isinstance(market.get("raw_json"), dict) else {}
    event = raw.get("event") if isinstance(raw.get("event"), dict) else {}
    title = event.get("title") or market.get("event_slug") or market.get("question") or ""
    return normalize_event_name(str(title))


def _extract_pm_line(market: Mapping[str, Any]) -> Any:
    if market.get("line") not in (None, ""):
        return market.get("line")
    parsed = market.get("parsed_terms") if isinstance(market.get("parsed_terms"), dict) else {}
    if parsed.get("line") not in (None, ""):
        return parsed.get("line")
    text = " ".join(str(market.get(key) or "") for key in ("question", "slug"))
    import re

    match = re.search(r"(?:O/U|over/under|over|under)\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
    return match.group(1) if match else ""


def _group_overround(group: Mapping[str, Any]) -> float | None:
    vals = []
    for row in group.get("rows", []) or []:
        odds = _float_or_none(row.get("decimal_odds"))
        if odds and odds > 1:
            vals.append(1.0 / odds)
    return sum(vals) - 1.0 if vals else None


def _coerce_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else [value]
        except json.JSONDecodeError:
            return [part.strip() for part in value.split(",") if part.strip()]
    if value in (None, ""):
        return []
    return [value]


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _load_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _load_jsonl_or_csv(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else list(payload.get("rows", [])) if isinstance(payload, dict) else []
    return _load_csv(path)


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    extras = [key for row in rows for key in row.keys() if key not in columns]
    fieldnames = list(dict.fromkeys([*columns, *extras]))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _markdown_table(rows: list[Mapping[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(col, ""))[:140].replace("|", "\\|") for col in columns) + " |")
    return "\n".join(lines)


def _time_diagnostics(rows: list[Mapping[str, Any]], *, status_key: str) -> list[dict[str, Any]]:
    buckets = Counter()
    for row in rows:
        value = _float_or_none(row.get("time_diff_minutes"))
        if value is None:
            bucket = "missing"
        elif value <= 30:
            bucket = "<=30m"
        elif value <= 180:
            bucket = "31-180m"
        elif value <= 1440:
            bucket = "181m-24h"
        else:
            bucket = ">24h"
        if row.get(status_key) in {"TIME_MISMATCH"}:
            bucket = f"TIME_MISMATCH:{bucket}"
        buckets[bucket] += 1
    return [{"bucket": key, "rows": value} for key, value in buckets.most_common()]


def _line_diagnostics(rows: list[Mapping[str, Any]], *, status_key: str) -> list[dict[str, Any]]:
    counts = Counter("LINE_MISMATCH" if row.get(status_key) == "LINE_MISMATCH" else "LINE_OK_OR_NOT_APPLICABLE" for row in rows)
    return [{"status": key, "rows": value} for key, value in counts.most_common()]


def _resolve_latest_path(path: str | Path, *, default: Path) -> Path:
    text = str(path)
    if text.strip().lower() in {"", "latest"}:
        return default
    return Path(path)


def _resolve_optional_latest(path: str | Path | None, default: Path) -> Path | None:
    if path is None:
        return default if default.exists() else None
    return _resolve_latest_path(path, default=default)


def _safe_meta(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    # Defense-in-depth: drop any accidental sensitive fields before embedding.
    text = json.dumps(payload, default=str)
    for forbidden in ("THE_ODDS_API_KEY", "api_key", "Authorization", "authorization"):
        if forbidden in text:
            return {"metadata_redacted": True}
    return payload if isinstance(payload, dict) else {}
