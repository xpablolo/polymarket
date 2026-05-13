"""Conservative football matching between Polymarket markets and external odds.

This module is research-only: it never places orders, never signs anything, and
only combines stored public Polymarket market/orderbook data with local CSV odds.
"""

from __future__ import annotations

import csv
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.football_market_parsing import external_subtype_for_provider_market, infer_market_subtype, parse_football_market_terms, subtype_compatibility
from pm_sports.data.loaders import write_rows_csv
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.math.odds_math import external_odds_group_key, normalize_external_market_type


DEFAULT_MATCH_THRESHOLD = 0.60
HIGH_CONFIDENCE_THRESHOLD = 0.85
MEDIUM_CONFIDENCE_THRESHOLD = 0.70
DEFAULT_MAX_TIME_DIFF_MINUTES = 180
DEFAULT_MAX_TIME_DIFF_MINUTES_ENDDATE_FALLBACK = 1440
MATCH_DECISIONS = {
    "MATCH_HIGH_CONFIDENCE",
    "MATCH_MEDIUM_CONFIDENCE",
    "MATCH_LOW_CONFIDENCE",
    "AMBIGUOUS_MATCH",
    "NO_MATCH",
    "REJECT_MARKET_TYPE_MISMATCH",
    "REJECT_OUTCOME_MISMATCH",
    "REJECT_TIME_MISMATCH",
    "REJECT_SPORT_MISMATCH",
    "REJECT_OVER_UNDER_LINE_MISMATCH",
    "REJECT_RULES_MISMATCH",
    "REJECT_LOW_SCORE",
}
FOOTBALL_POSITIVE_MATCHES_REVIEW_COLUMNS = [
    "review_status",
    "decision",
    "confidence",
    "manual_review_required",
    "suggested_reason",
    "matching_notes",
    "pm_market_id",
    "pm_event_id",
    "pm_slug",
    "pm_question",
    "pm_market_type",
    "pm_start_time",
    "external_group_id",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "external_market_type",
    "bookmaker",
    "line",
    "handicap",
    "team_match_score",
    "time_match_score",
    "market_type_match_score",
    "outcome_match_score",
    "final_match_score",
    "time_diff_minutes",
]


@dataclass(frozen=True)
class ResolvedTime:
    time_value: str
    time_source: str
    parse_status: str
    warning: str = ""


def normalize_team_name(value: str, aliases: dict[str, str] | None = None) -> str:
    """Normalize football names: lowercase, no accents/punctuation, FC variants, suffix cleanup."""
    aliases = aliases or {}
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = text.replace("f.c.", "fc").replace("f c", "fc")
    text = re.sub(r"[’'`.]", "", text)
    text = re.sub(r"[^a-z0-9&+ -]+", " ", text)
    text = re.sub(r"\b(fc|cf|sc|club de futbol|football club|soccer club)\b", " ", text)
    text = re.sub(r"\b(mens|women|womens|u\d{2}|under \d{2})\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Apply aliases after suffix cleanup, then once more in case the alias itself
    # contains punctuation/suffix noise.
    aliased = aliases.get(text, text)
    if aliased != text:
        return normalize_team_name(aliased, {})
    return text


def normalize_text(value: str, aliases: dict[str, str] | None = None) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("f.c.", "fc")
    text = re.sub(r"[’'`.]", "", text)
    text = re.sub(r"[^a-z0-9&+ -]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if aliases:
        for raw, canonical in sorted(aliases.items(), key=lambda item: len(item[0]), reverse=True):
            raw_norm = normalize_team_name(raw, {})
            canonical_norm = normalize_team_name(canonical, {})
            text = re.sub(rf"(?<![a-z0-9]){re.escape(raw_norm)}(?![a-z0-9])", canonical_norm, text)
    return text


def load_team_aliases(path: str | Path = "config/markets.yaml") -> dict[str, str]:
    config_path = Path(path)
    if not config_path.exists():
        return {}
    try:
        import yaml  # type: ignore

        payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        aliases = ((payload.get("markets") or {}).get("football_aliases") or {}) if isinstance(payload, dict) else {}
        if isinstance(aliases, dict):
            return {normalize_team_name(str(key), {}): normalize_team_name(str(value), {}) for key, value in aliases.items()}
    except Exception:
        return {}
    return {}


def group_external_odds_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        materialized = dict(row)
        materialized["market_type"] = normalize_external_market_type(str(materialized.get("market_type", "")))
        groups[external_odds_group_key(materialized)].append(materialized)

    output: list[dict[str, Any]] = []
    for idx, (key, group_rows) in enumerate(groups.items(), start=1):
        first = group_rows[0]
        event_identity = _external_event_identity(first)
        output.append(
            {
                "group_id": f"ext-{idx}",
                "group_key": key,
                "event_identity": event_identity,
                "rows": group_rows,
                "event_name": first.get("event_name", ""),
                "home_team": first.get("home_team", ""),
                "away_team": first.get("away_team", ""),
                "start_time": first.get("start_time", ""),
                "sport": str(first.get("sport", "")).lower(),
                "league": first.get("league", ""),
                "market_type": normalize_external_market_type(str(first.get("market_type", ""))),
                "bookmaker": first.get("bookmaker", ""),
                "provider_market_key": first.get("provider_market_key", ""),
                "line": first.get("line", ""),
                "handicap": first.get("handicap", ""),
                "period": first.get("external_period") or first.get("period", ""),
                "external_market_subtype": first.get("external_market_subtype") or external_subtype_for_provider_market(str(first.get("provider_market_key") or ""), str(first.get("market_type") or "")).market_subtype,
                "external_period": first.get("external_period") or first.get("period", ""),
                "external_supported_for_pm_matching": first.get("external_supported_for_pm_matching", True),
                "valid_market_group": all(bool(row.get("valid_market_group")) for row in group_rows),
                "warning": "; ".join(sorted({str(row.get("warning", "")) for row in group_rows if row.get("warning")})),
            }
        )
    return output


def match_polymarket_to_external(
    markets: list[dict[str, Any]],
    external_rows: list[dict[str, Any]],
    *,
    aliases: dict[str, str] | None = None,
    threshold: float = DEFAULT_MATCH_THRESHOLD,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
) -> dict[str, list[dict[str, Any]]]:
    """Conservatively match PM football markets to external odds groups."""
    aliases = aliases or load_team_aliases()
    football_markets = [enrich_market_time_fields(market) for market in markets if market.get("sport") == "football"]
    external_groups = group_external_odds_rows(external_rows)

    matched: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    unmatched_pm: list[dict[str, Any]] = []
    possible_matches: list[dict[str, Any]] = []
    used_external_group_ids: set[str] = set()
    ambiguous_group_ids: set[str] = set()

    for market in football_markets:
        scored = []
        for group in external_groups:
            score = score_market_to_external_group(market, group, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes)
            possible = {"market": market, "external_group": group, **score}
            possible_matches.append(possible)
            if str(score.get("decision", "")).startswith("MATCH_") and score["final_match_score"] >= threshold:
                scored.append(possible)
        if not scored:
            unmatched_pm.append({"market": market, "reason": "NO_MATCH", "decision": "NO_MATCH"})
            continue
        if len(scored) > 1:
            ambiguous_record = {
                "market": market,
                "candidates": sorted(scored, key=lambda item: item["final_match_score"], reverse=True),
                "reason": "AMBIGUOUS_MATCH",
                "decision": "AMBIGUOUS_MATCH",
            }
            ambiguous.append(ambiguous_record)
            ambiguous_group_ids.update(item["external_group"]["group_id"] for item in scored)
            continue
        for item in sorted(scored, key=lambda row: row["final_match_score"], reverse=True):
            matched.append(item)
            used_external_group_ids.add(item["external_group"]["group_id"])

    unmatched_external = [
        {"external_group": group, "reason": "UNMATCHED_EXTERNAL"}
        for group in external_groups
        if group["group_id"] not in used_external_group_ids and group["group_id"] not in ambiguous_group_ids
    ]
    return {
        "matched": matched,
        "unmatched_polymarket": unmatched_pm,
        "unmatched_external": unmatched_external,
        "ambiguous_matches": ambiguous,
        "possible_matches": possible_matches,
    }


def filter_pm_markets_for_provider_matching(
    markets: list[dict[str, Any]],
    orderbooks: list[dict[str, Any]] | None,
    config: EffectiveConfig | None = None,
    *,
    diagnostics_only: bool = False,
) -> dict[str, Any]:
    """Return a clean PM universe for provider matching plus audit counts."""
    orderbooks = orderbooks or []
    book_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for book in orderbooks:
        book_by_market[str(book.get("market_id") or "")].append(book)
    supported_types = {"match_winner", "draw", "over_under"}
    annotated: list[dict[str, Any]] = []
    supported: list[dict[str, Any]] = []
    reason_counts: Counter[str] = Counter()
    subtype_counts: Counter[str] = Counter()
    unsupported_subtype_counts: Counter[str] = Counter()
    require_books = bool(getattr(config, "matching_require_orderbook_for_provider_matching", True)) and not diagnostics_only
    for market in markets:
        row = enrich_market_time_fields(market)
        market_id = str(row.get("market_id") or "")
        market_type = normalize_external_market_type(str(row.get("market_type") or ""))
        subtype = infer_market_subtype(str(row.get("question") or ""), market_type, row)
        row.update(subtype.to_row(prefix="pm"))
        token_ids = _coerce_list(row.get("clobTokenIds"))
        books = book_by_market.get(market_id, [])
        if str(row.get("sport") or "") != "football":
            reason = "UNKNOWN_SPORT"
        elif bool(row.get("closed")):
            reason = "CLOSED_MARKET"
        elif not bool(row.get("enable_order_book")):
            reason = "NO_ORDERBOOK"
        elif not token_ids:
            reason = "INVALID_TOKEN_IDS"
        elif market_type not in supported_types:
            reason = "UNSUPPORTED_MARKET_TYPE"
        elif not subtype.is_supported_for_external_fair_value:
            reason = subtype.unsupported_reason or "UNSUPPORTED_MARKET_SUBTYPE"
        elif row.get("pm_time_parse_status") == "MISSING":
            reason = "MISSING_EVENT_TIME"
        elif require_books and not books:
            reason = "NO_ORDERBOOK"
        elif require_books and not any(_book_has_bid_ask(book) for book in books):
            reason = "NO_BID_ASK"
        else:
            reason = "SUPPORTED"
        row["pm_universe_filter_status"] = "SUPPORTED" if reason == "SUPPORTED" else "FILTERED"
        row["pm_universe_filter_reason"] = reason
        annotated.append(row)
        reason_counts[reason] += 1
        subtype_counts[subtype.market_subtype] += 1
        if not subtype.is_supported_for_external_fair_value:
            unsupported_subtype_counts[subtype.market_subtype] += 1
            reason_counts["UNSUPPORTED_MARKET_SUBTYPE"] += 1
        if reason == "SUPPORTED":
            supported.append(row)
    return {
        "supported_markets": supported,
        "annotated_markets": annotated,
        "summary": {
            "raw_pm_markets": len(markets),
            "filtered_pm_markets": len(supported),
            "filter_reason_counts": dict(reason_counts),
            "filtered_out_by_market_type": {key: value for key, value in reason_counts.items() if key == "UNSUPPORTED_MARKET_TYPE"},
            "filtered_out_by_market_subtype": dict(unsupported_subtype_counts),
            "supported_subtype_counts": dict(Counter(str(row.get("pm_market_subtype") or "") for row in supported)),
            "unsupported_subtype_counts": dict(unsupported_subtype_counts),
            "market_subtype_counts": dict(subtype_counts),
        },
    }


def score_market_to_external_group(
    market: dict[str, Any],
    group: dict[str, Any],
    *,
    aliases: dict[str, str] | None = None,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
) -> dict[str, Any]:
    aliases = aliases or {}
    sport_score = sport_match_score(market.get("sport"), group.get("sport"))
    team_score = team_match_score(market, group, aliases=aliases)
    resolved_time = resolve_pm_event_time(market)
    max_allowed = _max_time_diff_for_resolved_time(resolved_time, team_score=team_score, default=max_time_diff_minutes)
    time_score, time_diff_minutes, time_rejected = time_match_detail(
        resolved_time.time_value,
        group.get("start_time"),
        market_type=str(group.get("market_type", "")) or str(market.get("market_type", "")),
        is_live=any(bool(row.get("is_live")) for row in group.get("rows", [])),
        max_time_diff_minutes=max_allowed,
    )
    type_score = market_type_match_score(str(market.get("market_type", "unknown")), str(group.get("market_type", "unknown")))
    pm_subtype = infer_market_subtype(str(market.get("question") or ""), str(market.get("market_type") or ""), market)
    external_subtype = external_subtype_for_provider_market("", str(group.get("market_type") or ""))
    external_subtype = external_subtype_for_provider_market(str(group.get("provider_market_key") or ""), str(group.get("market_type") or "")) if group.get("provider_market_key") else external_subtype
    if group.get("external_market_subtype"):
        external_subtype = external_subtype_for_provider_market("h2h" if group.get("external_market_subtype") == "full_time_1x2" else "totals" if group.get("external_market_subtype") == "full_time_over_under" else "", str(group.get("market_type") or ""))
    subtype_match, subtype_score, subtype_rejection_reason = subtype_compatibility(pm_subtype, external_subtype)
    line_score, line_mismatch, line_rejection_reason = over_under_line_detail(market, group)
    rules_score, rules_mismatch = rules_match_score(market, group)
    outcome_score = outcome_mapping_score(market, group, aliases=aliases)
    league_bonus = 0.0
    pm_league = normalize_text(str(market.get("league", "")), aliases)
    ext_league = normalize_text(str(group.get("league", "")), aliases)
    if pm_league and ext_league and (pm_league == ext_league or pm_league in ext_league or ext_league in pm_league):
        league_bonus = 0.05
    final = min(1.0, (team_score * 0.30) + (time_score * 0.20) + (type_score * 0.25) + (outcome_score * 0.20) + (line_score * 0.03) + (rules_score * 0.02) + league_bonus)
    if normalize_team_name(str(group.get("home_team", "")), aliases) and normalize_team_name(str(group.get("away_team", "")), aliases) and team_score == 0.0:
        # For team-vs-team markets, matching by time/league/type alone is too
        # loose. Keep it below the usable threshold unless at least one team name
        # or normalized event identity overlaps.
        final = min(final, 0.49)
    decision_time_score = min(time_score, 0.84) if resolved_time.warning == "TIME_SOURCE_ENDDATE_FALLBACK" else time_score
    decision = match_decision(
        market=market,
        group=group,
        sport_score=sport_score,
        team_score=team_score,
        time_score=decision_time_score,
        time_rejected=time_rejected,
        type_score=type_score,
        outcome_score=outcome_score,
        subtype_match=subtype_match,
        subtype_rejection_reason=subtype_rejection_reason,
        line_mismatch=line_mismatch,
        line_rejection_reason=line_rejection_reason,
        rules_mismatch=rules_mismatch,
        final=final,
    )
    if not str(decision).startswith("MATCH_"):
        final = min(final, 0.59)
    confidence = confidence_from_score(final)
    if decision == "MATCH_HIGH_CONFIDENCE":
        confidence = "high"
    elif decision == "MATCH_MEDIUM_CONFIDENCE":
        confidence = "medium"
    elif decision == "MATCH_LOW_CONFIDENCE":
        confidence = "low"
    return {
        "sport_match_score": round(sport_score, 4),
        "team_match_score": round(team_score, 4),
        "time_match_score": round(time_score, 4),
        "market_type_match_score": round(type_score, 4),
        "pm_market_subtype": pm_subtype.market_subtype,
        "external_market_subtype": external_subtype.market_subtype,
        "subtype_match": subtype_match,
        "subtype_match_score": round(subtype_score, 4),
        "subtype_rejection_reason": subtype_rejection_reason,
        "pm_subtype_supported": pm_subtype.is_supported_for_external_fair_value,
        "external_subtype_supported": external_subtype.is_supported_for_external_fair_value,
        "outcome_match_score": round(outcome_score, 4),
        "rules_match_score": round(rules_score, 4),
        "line_match_score": round(line_score, 4),
        "time_diff_minutes": time_diff_minutes,
        "pm_time_used": resolved_time.time_value,
        "pm_time_source": resolved_time.time_source,
        "pm_time_parse_status": resolved_time.parse_status,
        "pm_time_warning": resolved_time.warning,
        "provider_start_time": group.get("start_time", ""),
        "time_alignment_status": "TIME_REJECTED" if time_rejected else "TIME_MATCH" if time_diff_minutes is not None else "TIME_UNKNOWN",
        "line_rejection_reason": line_rejection_reason,
        "final_match_score": round(final, 4),
        "confidence": confidence,
        "decision": decision,
    }


def sport_match_score(pm_sport: Any, external_sport: Any) -> float:
    pm = str(pm_sport or "").strip().lower()
    ext = str(external_sport or "").strip().lower()
    if pm == "football" and ext in {"football", "soccer"}:
        return 1.0
    if not pm or not ext or "unknown" in {pm, ext}:
        return 0.0
    return 1.0 if pm == ext else 0.0


def team_match_score(market: dict[str, Any], group: dict[str, Any], *, aliases: dict[str, str] | None = None) -> float:
    aliases = aliases or {}
    pm_text = normalize_text(
        " ".join(
            str(value or "")
            for value in [
                market.get("question"),
                market.get("slug"),
                market.get("event_slug"),
                market.get("description"),
                " ".join(str(item) for item in (market.get("outcomes") or [])),
            ]
        ),
        aliases,
    )
    home = normalize_team_name(str(group.get("home_team", "")), aliases)
    away = normalize_team_name(str(group.get("away_team", "")), aliases)
    if home and away:
        home_hit = _contains_normalized(pm_text, home)
        away_hit = _contains_normalized(pm_text, away)
        if home_hit and away_hit:
            return 1.0
        if home_hit or away_hit:
            return 0.55
        return 0.0
    event_name = normalize_text(str(group.get("event_name", "")), aliases)
    if event_name and (event_name in pm_text or pm_text in event_name):
        return 0.80
    # Tournament/out-right markets often have empty home/away. Score by event name
    # and league text only, deliberately below high-confidence unless time/type agree.
    if event_name:
        event_tokens = set(event_name.split())
        pm_tokens = set(pm_text.split())
        overlap = len(event_tokens & pm_tokens) / max(1, len(event_tokens | pm_tokens))
        return min(0.65, overlap * 1.5)
    return 0.0


def time_match_score(pm_start: Any, external_start: Any) -> float:
    pm_dt = parse_datetime(pm_start)
    ext_dt = parse_datetime(external_start)
    if pm_dt is None or ext_dt is None:
        return 0.0
    delta_hours = abs((pm_dt - ext_dt).total_seconds()) / 3600.0
    if delta_hours <= 2:
        return 1.0
    if delta_hours <= 6:
        return 0.85
    if delta_hours <= 12:
        return 0.65
    if delta_hours <= 24:
        return 0.35
    return 0.0


def time_match_detail(
    pm_start: Any,
    external_start: Any,
    *,
    market_type: str,
    is_live: bool,
    max_time_diff_minutes: int = DEFAULT_MAX_TIME_DIFF_MINUTES,
) -> tuple[float, float | None, bool]:
    pm_dt = parse_datetime(pm_start)
    ext_dt = parse_datetime(external_start)
    if pm_dt is None or ext_dt is None:
        return 0.0, None, False
    diff_minutes = abs((pm_dt - ext_dt).total_seconds()) / 60.0
    normalized_type = normalize_external_market_type(market_type)
    allowed = float(max_time_diff_minutes)
    if normalized_type == "tournament_winner":
        allowed = max(allowed, 14 * 24 * 60.0)
    if normalized_type == "next_goal" or is_live:
        allowed = min(allowed, 30.0)
    if diff_minutes > allowed:
        return 0.0, round(diff_minutes, 2), True
    if diff_minutes <= 120:
        return 1.0, round(diff_minutes, 2), False
    if diff_minutes <= allowed:
        return max(0.70, 1.0 - (diff_minutes / max(allowed, 1.0)) * 0.30), round(diff_minutes, 2), False
    return 0.0, round(diff_minutes, 2), True


def market_type_match_score(pm_market_type: str, external_market_type: str) -> float:
    pm = normalize_external_market_type(pm_market_type)
    ext = normalize_external_market_type(external_market_type)
    if pm == ext:
        return 1.0
    if pm == "match_winner" and ext in {"1x2", "two_way", "match_winner"}:
        return 1.0
    if pm == "draw" and ext in {"1x2", "match_winner"}:
        return 0.90
    if pm == "over_under" and ext == "over_under":
        return 1.0
    if pm in {"spread", "handicap"} and ext in {"spread", "handicap"}:
        return 1.0
    if pm in {"to_advance", "tournament_winner", "next_goal"} and pm == ext:
        return 1.0
    return 0.0


def over_under_line_score(market: dict[str, Any], group: dict[str, Any]) -> tuple[float, bool]:
    score, mismatch, _ = over_under_line_detail(market, group)
    return score, mismatch


def over_under_line_detail(market: dict[str, Any], group: dict[str, Any]) -> tuple[float, bool, str]:
    pm_type = normalize_external_market_type(str(market.get("market_type", "")))
    ext_type = normalize_external_market_type(str(group.get("market_type", "")))
    if pm_type != "over_under" and ext_type != "over_under":
        return 1.0, False, ""
    pm_line = _extract_line_from_market(market)
    ext_line = _float_or_none(group.get("line"))
    if pm_line is None:
        return 0.0, True, "REJECT_OVER_UNDER_LINE_MISSING"
    if ext_line is None:
        return 0.0, True, "REJECT_OVER_UNDER_LINE_MISSING"
    return (1.0, False, "") if abs(pm_line - ext_line) <= 0.01 else (0.0, True, "REJECT_OVER_UNDER_LINE_MISMATCH")


def rules_match_score(market: dict[str, Any], group: dict[str, Any]) -> tuple[float, bool]:
    text = normalize_text(" ".join(str(market.get(key, "")) for key in ("question", "description", "rules", "slug")))
    period = normalize_text(str(group.get("period", "")))
    external_full_time = period in {"full time", "fulltime", "90 min", "90 minutes", "regular time"}
    external_extra_time = period in {"extra time", "overtime", "after extra time", "including extra time"}
    pm_full_time = any(phrase in text for phrase in ("90 min", "90 minutes", "regular time", "full time", "fulltime"))
    pm_extra_time = any(phrase in text for phrase in ("extra time", "overtime", "including extra time"))
    if (pm_full_time and external_extra_time) or (pm_extra_time and external_full_time):
        return 0.0, True
    return 1.0, False


def outcome_mapping_score(market: dict[str, Any], group: dict[str, Any], *, aliases: dict[str, str] | None = None) -> float:
    aliases = aliases or {}
    market_outcomes = _coerce_list(market.get("outcomes"))
    external_outcomes = [str(row.get("outcome", "")) for row in group.get("rows", []) if str(row.get("outcome", "")).strip()]
    if not external_outcomes:
        return 0.0
    pm_norm = {normalize_team_name(str(outcome), aliases) for outcome in market_outcomes if str(outcome).strip()}
    ext_norm = {normalize_team_name(str(outcome), aliases) for outcome in external_outcomes if str(outcome).strip()}
    if ext_norm and ext_norm <= pm_norm:
        return 1.0
    if pm_norm and ext_norm and pm_norm & ext_norm:
        return 0.75

    question = normalize_text(" ".join(str(market.get(key, "")) for key in ("question", "slug", "description")), aliases)
    pm_yes_no = {"yes", "no"} <= pm_norm or {"y", "n"} <= pm_norm
    if pm_yes_no:
        mentioned = [outcome for outcome in ext_norm if outcome and _contains_normalized(question, outcome)]
        if len(mentioned) == 1:
            return 1.0
        if len(mentioned) > 1 and normalize_external_market_type(str(group.get("market_type", ""))) in {"1x2", "two_way", "match_winner"}:
            return 0.70
        if normalize_external_market_type(str(group.get("market_type", ""))) == "over_under":
            if ("over" in question and "over" in ext_norm) or ("under" in question and "under" in ext_norm):
                return 0.85
            if {"over", "under"} <= ext_norm:
                return 0.70
    if normalize_external_market_type(str(group.get("market_type", ""))) == "tournament_winner":
        mentioned = [outcome for outcome in ext_norm if outcome and _contains_normalized(question, outcome)]
        return 0.85 if len(mentioned) == 1 else 0.55
    if normalize_external_market_type(str(group.get("market_type", ""))) in {"spread", "handicap"}:
        return 0.70 if pm_yes_no else 0.0
    return 0.0


def match_decision(
    *,
    market: dict[str, Any],
    group: dict[str, Any],
    sport_score: float,
    team_score: float,
    time_score: float,
    time_rejected: bool,
    type_score: float,
    outcome_score: float,
    subtype_match: bool = True,
    subtype_rejection_reason: str = "",
    line_mismatch: bool = False,
    line_rejection_reason: str = "",
    rules_mismatch: bool = False,
    final: float = 0.0,
) -> str:
    if sport_score < 1.0:
        return "REJECT_SPORT_MISMATCH"
    if type_score <= 0.0:
        return "REJECT_MARKET_TYPE_MISMATCH"
    if not subtype_match:
        return subtype_rejection_reason or "MARKET_SUBTYPE_MISMATCH"
    if line_mismatch:
        return line_rejection_reason or "REJECT_OVER_UNDER_LINE_MISMATCH"
    if rules_mismatch:
        return "REJECT_RULES_MISMATCH"
    if time_rejected:
        return "REJECT_TIME_MISMATCH"
    if outcome_score <= 0.0:
        return "REJECT_OUTCOME_MISMATCH"
    if final < DEFAULT_MATCH_THRESHOLD:
        return "REJECT_LOW_SCORE"
    high_clear = (
        final >= HIGH_CONFIDENCE_THRESHOLD
        and team_score >= 0.55
        and type_score >= 0.90
        and outcome_score >= 0.80
        and (time_score >= 0.85 or normalize_external_market_type(str(group.get("market_type", ""))) == "tournament_winner")
    )
    if high_clear:
        return "MATCH_HIGH_CONFIDENCE"
    if final >= MEDIUM_CONFIDENCE_THRESHOLD:
        return "MATCH_MEDIUM_CONFIDENCE"
    return "MATCH_LOW_CONFIDENCE"


def confidence_from_score(score: float) -> str:
    if score >= HIGH_CONFIDENCE_THRESHOLD:
        return "high"
    if score >= MEDIUM_CONFIDENCE_THRESHOLD:
        return "medium"
    return "low"


def parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        number = int(text)
        if number > 10_000_000_000:
            number = number / 1000
        return datetime.fromtimestamp(number, tz=timezone.utc)
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def resolve_pm_event_time(market: dict[str, Any]) -> ResolvedTime:
    raw = market.get("raw_json") if isinstance(market.get("raw_json"), dict) else {}
    event = raw.get("event") if isinstance(raw.get("event"), dict) else {}
    raw_market = raw.get("market") if isinstance(raw.get("market"), dict) else {}
    candidates = [
        ("game_start_time", raw_market.get("gameStartTime")),
        ("event_start_time", event.get("startTime")),
        ("market_start_time", market.get("start_time")),
        ("event_start_date", event.get("eventDate")),
        ("market_end_time", raw_market.get("endDate") or market.get("end_time")),
        ("event_end_date", event.get("endDate")),
    ]
    for source, value in candidates:
        if value in (None, ""):
            continue
        parsed = parse_datetime(value)
        if parsed is None:
            if source == "event_start_date":
                parsed = parse_datetime(f"{value}T00:00:00Z")
            if parsed is None:
                continue
        warning = "TIME_SOURCE_ENDDATE_FALLBACK" if source in {"market_end_time", "event_end_date"} else ""
        return ResolvedTime(time_value=parsed.isoformat().replace("+00:00", "Z"), time_source=source, parse_status="PARSED", warning=warning)
    return ResolvedTime(time_value="", time_source="unknown", parse_status="MISSING", warning="TIME_MISSING")


def enrich_market_time_fields(market: dict[str, Any]) -> dict[str, Any]:
    row = dict(market)
    resolved = resolve_pm_event_time(row)
    row["pm_time_used"] = resolved.time_value
    row["pm_time_source"] = resolved.time_source
    row["pm_time_parse_status"] = resolved.parse_status
    row["pm_time_warning"] = resolved.warning
    return row


def _max_time_diff_for_resolved_time(resolved: ResolvedTime, *, team_score: float, default: int) -> int:
    if resolved.warning == "TIME_SOURCE_ENDDATE_FALLBACK" and team_score >= 0.55:
        return DEFAULT_MAX_TIME_DIFF_MINUTES_ENDDATE_FALLBACK
    return int(default)


def save_matching_report(
    match_result: dict[str, list[dict[str, Any]]],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    universe_profile: str = "football_only",
    command: str = "match-odds",
    parameters: dict[str, Any] | None = None,
    external_rows_count: int = 0,
    polymarket_markets_count: int = 0,
) -> dict[str, Path]:
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    csv_path = reports_dir / f"football_odds_matching_{stamp}.csv"
    md_path = reports_dir / f"football_odds_matching_{stamp}.md"
    rows = matching_report_rows(match_result)
    write_rows_csv(csv_path, rows)
    markdown = render_matching_markdown(match_result, external_rows_count=external_rows_count, polymarket_markets_count=polymarket_markets_count, config=config)
    md_path.write_text(markdown, encoding="utf-8")
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored football market universe", "local external odds CSV"],
        "command": command,
        "parameters": parameters or {},
        "universe_profile": universe_profile,
        "filters_applied": {"football_only": universe_profile == "football_only"},
        "errors": [],
    }
    csv_meta = write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta)
    md_meta = write_artifact_metadata(md_path, row_count=len(rows), run_meta=run_meta)
    return {"csv": csv_path, "markdown": md_path, "csv_meta": csv_meta, "markdown_meta": md_meta}


def save_positive_matches_review(
    match_result: dict[str, list[dict[str, Any]]],
    config: EffectiveConfig,
    data_dir: str | Path,
    *,
    universe_profile: str = "football_only",
    command: str = "football-fair-value",
    parameters: dict[str, Any] | None = None,
) -> dict[str, Path]:
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    csv_path = reports_dir / f"football_positive_matches_review_{stamp}.csv"
    rows = positive_matches_review_rows(match_result)
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FOOTBALL_POSITIVE_MATCHES_REVIEW_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": ["stored football market universe", "local validated external odds CSV"],
        "command": command,
        "parameters": parameters or {},
        "universe_profile": universe_profile,
        "filters_applied": {"football_only": universe_profile == "football_only"},
        "manual_review": "No auto-approval. review_status is PENDING by default.",
        "errors": [],
    }
    return {"csv": csv_path, "csv_meta": write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta)}


def positive_matches_review_rows(match_result: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in sorted(match_result.get("matched", []), key=lambda row: float(row.get("final_match_score") or 0.0), reverse=True):
        market = item["market"]
        group = item["external_group"]
        rows.append(
            {
                "review_status": "PENDING",
                "decision": item.get("decision", ""),
                "confidence": item.get("confidence", ""),
                "manual_review_required": "TRUE",
                "suggested_reason": "Positive match requires human verification before any research candidate is used.",
                "matching_notes": "",
                "pm_market_id": market.get("market_id", ""),
                "pm_event_id": market.get("event_id", ""),
                "pm_slug": market.get("slug", ""),
                "pm_question": market.get("question", ""),
                "pm_market_type": market.get("market_type", ""),
                "pm_start_time": market.get("start_time", ""),
                "external_group_id": group.get("group_id", ""),
                "event_name": group.get("event_name", ""),
                "home_team": group.get("home_team", ""),
                "away_team": group.get("away_team", ""),
                "start_time": group.get("start_time", ""),
                "sport": group.get("sport", ""),
                "league": group.get("league", ""),
                "external_market_type": group.get("market_type", ""),
                "bookmaker": group.get("bookmaker", ""),
                "line": group.get("line", ""),
                "handicap": group.get("handicap", ""),
                "team_match_score": item.get("team_match_score", ""),
                "time_match_score": item.get("time_match_score", ""),
                "market_type_match_score": item.get("market_type_match_score", ""),
                "outcome_match_score": item.get("outcome_match_score", ""),
                "final_match_score": item.get("final_match_score", ""),
                "time_diff_minutes": item.get("time_diff_minutes", ""),
            }
        )
    return rows


def matching_report_rows(match_result: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in match_result.get("matched", []):
        market = item["market"]
        group = item["external_group"]
        rows.append(
            {
                "status": "matched",
                "market_id": market.get("market_id", ""),
                "question": market.get("question", ""),
                "pm_market_type": market.get("market_type", ""),
                "pm_market_subtype": item.get("pm_market_subtype", market.get("pm_market_subtype", "")),
                "external_event_name": group.get("event_name", ""),
                "external_bookmaker": group.get("bookmaker", ""),
                "external_market_type": group.get("market_type", ""),
                "external_market_subtype": item.get("external_market_subtype", group.get("external_market_subtype", "")),
                "subtype_match": item.get("subtype_match", ""),
                "subtype_match_score": item.get("subtype_match_score", ""),
                "subtype_rejection_reason": item.get("subtype_rejection_reason", ""),
                "team_match_score": item.get("team_match_score"),
                "time_match_score": item.get("time_match_score"),
                "market_type_match_score": item.get("market_type_match_score"),
                "outcome_match_score": item.get("outcome_match_score"),
                "final_match_score": item.get("final_match_score"),
                "pm_time_used": item.get("pm_time_used", ""),
                "pm_time_source": item.get("pm_time_source", ""),
                "provider_start_time": item.get("provider_start_time", ""),
                "time_diff_minutes": item.get("time_diff_minutes", ""),
                "time_alignment_status": item.get("time_alignment_status", ""),
                "line_rejection_reason": item.get("line_rejection_reason", ""),
                "confidence": item.get("confidence"),
                "decision": item.get("decision", ""),
                "reason": "",
            }
        )
    for item in match_result.get("ambiguous_matches", []):
        market = item["market"]
        rows.append({"status": "ambiguous", "market_id": market.get("market_id", ""), "question": market.get("question", ""), "decision": item.get("decision", "AMBIGUOUS_MATCH"), "reason": item.get("reason", "AMBIGUOUS_MATCH")})
    for item in match_result.get("unmatched_polymarket", []):
        market = item["market"]
        rows.append({"status": "unmatched_polymarket", "market_id": market.get("market_id", ""), "question": market.get("question", ""), "decision": item.get("decision", "NO_MATCH"), "reason": item.get("reason", "NO_MATCH")})
    for item in match_result.get("unmatched_external", []):
        group = item["external_group"]
        rows.append({"status": "unmatched_external", "external_event_name": group.get("event_name", ""), "external_bookmaker": group.get("bookmaker", ""), "external_market_type": group.get("market_type", ""), "reason": item.get("reason", "UNMATCHED_EXTERNAL")})
    for item in match_result.get("possible_matches", []):
        if str(item.get("decision", "")).startswith("MATCH_"):
            continue
        market = item["market"]
        group = item["external_group"]
        rows.append(
            {
                "status": "possible_rejected",
                "market_id": market.get("market_id", ""),
                "question": market.get("question", ""),
                "pm_market_type": market.get("market_type", ""),
                "pm_market_subtype": item.get("pm_market_subtype", market.get("pm_market_subtype", "")),
                "external_event_name": group.get("event_name", ""),
                "external_bookmaker": group.get("bookmaker", ""),
                "external_market_type": group.get("market_type", ""),
                "external_market_subtype": item.get("external_market_subtype", group.get("external_market_subtype", "")),
                "subtype_match": item.get("subtype_match", ""),
                "subtype_match_score": item.get("subtype_match_score", ""),
                "subtype_rejection_reason": item.get("subtype_rejection_reason", ""),
                "final_match_score": item.get("final_match_score"),
                "pm_time_used": item.get("pm_time_used", ""),
                "pm_time_source": item.get("pm_time_source", ""),
                "provider_start_time": item.get("provider_start_time", ""),
                "time_diff_minutes": item.get("time_diff_minutes", ""),
                "time_alignment_status": item.get("time_alignment_status", ""),
                "line_rejection_reason": item.get("line_rejection_reason", ""),
                "confidence": item.get("confidence"),
                "decision": item.get("decision", ""),
                "reason": item.get("decision", ""),
            }
        )
    return rows


def render_matching_markdown(match_result: dict[str, list[dict[str, Any]]], *, external_rows_count: int, polymarket_markets_count: int, config: EffectiveConfig) -> str:
    matched = match_result.get("matched", [])
    confidence_counts = Counter(str(item.get("confidence", "unknown")) for item in matched)
    rejected_examples = matching_report_rows({
        "matched": [],
        "ambiguous_matches": match_result.get("ambiguous_matches", [])[:5],
        "unmatched_polymarket": match_result.get("unmatched_polymarket", [])[:5],
        "unmatched_external": match_result.get("unmatched_external", [])[:5],
    })
    lines = [
        "# Football odds matching report",
        "",
        f"generated_at: `{datetime.now(timezone.utc).isoformat()}`",
        f"config_hash: `{config.config_hash}`",
        "",
        "## Summary",
        f"- loaded external odds rows: {external_rows_count}",
        f"- PM football markets: {polymarket_markets_count}",
        f"- matched: {len(matched)}",
        f"- ambiguous: {len(match_result.get('ambiguous_matches', []))}",
        f"- unmatched PM: {len(match_result.get('unmatched_polymarket', []))}",
        f"- unmatched external: {len(match_result.get('unmatched_external', []))}",
        f"- possible matches audited: {len(match_result.get('possible_matches', []))}",
        "",
        "## Confidence distribution",
        *([f"- {name}: {count}" for name, count in confidence_counts.items()] or ["- none"]),
        "",
        "## Rejected examples",
        markdown_table(rejected_examples),
        "",
        "Safety: local CSV + stored public/read-only Polymarket data only; no alpha, no orders, no wallet, no keys.",
    ]
    return "\n".join(lines)


def markdown_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No rows._"
    columns = sorted({key for row in rows for key in row})[:12]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows[:30]:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _contains_normalized(text: str, needle: str) -> bool:
    if not needle:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", text) is not None


def _external_event_identity(row: dict[str, Any]) -> str:
    if row.get("event_id_external"):
        return str(row["event_id_external"])
    return "|".join(str(row.get(field, "")).strip().lower() for field in ("event_name", "home_team", "away_team", "start_time", "sport", "league", "market_type", "line"))


def _coerce_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else [value]
        except json.JSONDecodeError:
            return [value]
    if value in (None, ""):
        return []
    return [value]


def _float_or_none(value: Any) -> float | None:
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


def _book_has_bid_ask(book: dict[str, Any]) -> bool:
    has_bid = _truthy(book.get("has_bid")) or _float_or_none(book.get("best_bid")) is not None
    has_ask = _truthy(book.get("has_ask")) or _float_or_none(book.get("best_ask")) is not None
    return has_bid and has_ask


def _extract_line_from_market(market: dict[str, Any]) -> float | None:
    explicit = _float_or_none(market.get("pm_line"))
    if explicit is not None:
        return explicit
    return parse_football_market_terms(market).get("pm_line")


__all__ = [
    "DEFAULT_MAX_TIME_DIFF_MINUTES",
    "FOOTBALL_POSITIVE_MATCHES_REVIEW_COLUMNS",
    "MATCH_DECISIONS",
    "ResolvedTime",
    "confidence_from_score",
    "enrich_market_time_fields",
    "filter_pm_markets_for_provider_matching",
    "group_external_odds_rows",
    "load_team_aliases",
    "match_polymarket_to_external",
    "market_type_match_score",
    "normalize_team_name",
    "normalize_text",
    "parse_football_market_terms",
    "parse_datetime",
    "resolve_pm_event_time",
    "save_matching_report",
    "save_positive_matches_review",
    "score_market_to_external_group",
    "outcome_mapping_score",
    "positive_matches_review_rows",
    "team_match_score",
    "time_match_score",
]
