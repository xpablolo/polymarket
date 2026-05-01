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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.loaders import write_rows_csv
from pm_sports.data.market_universe import profile_reports_dir
from pm_sports.math.odds_math import external_odds_group_key, normalize_external_market_type


DEFAULT_MATCH_THRESHOLD = 0.60
HIGH_CONFIDENCE_THRESHOLD = 0.85
MEDIUM_CONFIDENCE_THRESHOLD = 0.70
DEFAULT_MAX_TIME_DIFF_MINUTES = 180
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
                "line": first.get("line", ""),
                "handicap": first.get("handicap", ""),
                "period": first.get("period", ""),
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
    football_markets = [market for market in markets if market.get("sport") == "football"]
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
    time_score, time_diff_minutes, time_rejected = time_match_detail(
        market.get("start_time"),
        group.get("start_time"),
        market_type=str(group.get("market_type", "")) or str(market.get("market_type", "")),
        is_live=any(bool(row.get("is_live")) for row in group.get("rows", [])),
        max_time_diff_minutes=max_time_diff_minutes,
    )
    type_score = market_type_match_score(str(market.get("market_type", "unknown")), str(group.get("market_type", "unknown")))
    line_score, line_mismatch = over_under_line_score(market, group)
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
    decision = match_decision(
        market=market,
        group=group,
        sport_score=sport_score,
        team_score=team_score,
        time_score=time_score,
        time_rejected=time_rejected,
        type_score=type_score,
        outcome_score=outcome_score,
        line_mismatch=line_mismatch,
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
        "outcome_match_score": round(outcome_score, 4),
        "rules_match_score": round(rules_score, 4),
        "line_match_score": round(line_score, 4),
        "time_diff_minutes": time_diff_minutes,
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
    if pm in {"to_advance", "tournament_winner", "next_goal"} and pm == ext:
        return 1.0
    return 0.0


def over_under_line_score(market: dict[str, Any], group: dict[str, Any]) -> tuple[float, bool]:
    pm_type = normalize_external_market_type(str(market.get("market_type", "")))
    ext_type = normalize_external_market_type(str(group.get("market_type", "")))
    if pm_type != "over_under" and ext_type != "over_under":
        return 1.0, False
    pm_line = _extract_line_from_market(market)
    ext_line = _float_or_none(group.get("line"))
    if ext_line is None:
        return 0.0, True
    if pm_line is None:
        # Cannot prove mismatch from PM text; keep conservative but not fatal.
        return 0.70, False
    return (1.0, False) if abs(pm_line - ext_line) <= 0.01 else (0.0, True)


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
            return 0.85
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
    line_mismatch: bool,
    rules_mismatch: bool,
    final: float,
) -> str:
    if sport_score < 1.0:
        return "REJECT_SPORT_MISMATCH"
    if type_score <= 0.0:
        return "REJECT_MARKET_TYPE_MISMATCH"
    if line_mismatch:
        return "REJECT_OVER_UNDER_LINE_MISMATCH"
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
                "external_event_name": group.get("event_name", ""),
                "external_bookmaker": group.get("bookmaker", ""),
                "external_market_type": group.get("market_type", ""),
                "team_match_score": item.get("team_match_score"),
                "time_match_score": item.get("time_match_score"),
                "market_type_match_score": item.get("market_type_match_score"),
                "outcome_match_score": item.get("outcome_match_score"),
                "final_match_score": item.get("final_match_score"),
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
                "external_event_name": group.get("event_name", ""),
                "external_bookmaker": group.get("bookmaker", ""),
                "external_market_type": group.get("market_type", ""),
                "final_match_score": item.get("final_match_score"),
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


def _extract_line_from_market(market: dict[str, Any]) -> float | None:
    text = normalize_text(" ".join(str(market.get(key, "")) for key in ("question", "slug", "description", "rules")))
    match = re.search(r"(?<![a-z0-9])(?:over|under|o/u|total goals?|goals?)\s*([0-9]+(?:\.[0-9]+)?)", text)
    if not match:
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:goals?|total)", text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except (TypeError, ValueError):
        return None


__all__ = [
    "DEFAULT_MAX_TIME_DIFF_MINUTES",
    "FOOTBALL_POSITIVE_MATCHES_REVIEW_COLUMNS",
    "MATCH_DECISIONS",
    "confidence_from_score",
    "group_external_odds_rows",
    "load_team_aliases",
    "match_polymarket_to_external",
    "market_type_match_score",
    "normalize_team_name",
    "normalize_text",
    "parse_datetime",
    "save_matching_report",
    "save_positive_matches_review",
    "score_market_to_external_group",
    "outcome_mapping_score",
    "positive_matches_review_rows",
    "team_match_score",
    "time_match_score",
]
