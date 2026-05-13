"""Conservative esports matching between PM markets and provider odds."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pm_sports.research.esports.esports_market_parsing import normalize_team_name, subtype_supported

REJECTION_REASONS = {"GAME_MISMATCH", "TEAM_ALIAS_NEEDED", "TIME_MISMATCH", "MARKET_SUBTYPE_MISMATCH", "MAP_NUMBER_MISMATCH", "LINE_MISMATCH", "OUTCOME_MISMATCH", "UNSUPPORTED_MARKET_SUBTYPE", "NO_PM_EVENT_MATCH"}


def load_esports_aliases(path: str = "config/markets.yaml") -> dict[str, str]:
    try:
        import yaml  # type: ignore
        payload = yaml.safe_load(open(path, encoding="utf-8")) or {}
        aliases = ((payload.get("markets") or {}).get("esports_aliases") or {}) if isinstance(payload, dict) else {}
        return {normalize_team_name(k, {}): normalize_team_name(v, {}) for k, v in aliases.items()} if isinstance(aliases, dict) else {}
    except Exception:
        return {}


def match_esports_markets(markets: list[dict[str, Any]], provider_rows: list[dict[str, Any]], *, aliases: dict[str, str] | None = None, max_time_diff_minutes: int = 240) -> dict[str, list[dict[str, Any]]]:
    aliases = load_esports_aliases() if aliases is None else aliases
    groups = group_provider_rows(provider_rows)
    matched: list[dict[str, Any]] = []
    unmatched_pm: list[dict[str, Any]] = []
    unmatched_external_ids = {group["group_id"] for group in groups}
    possible: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for market in [m for m in markets if m.get("sport") == "esports"]:
        match_candidates: list[dict[str, Any]] = []
        for group in groups:
            score = score_match(market, group, aliases=aliases, max_time_diff_minutes=max_time_diff_minutes)
            candidate = {"market": market, "external_group": group, **score}
            possible.append(candidate)
            if score["decision"] == "MATCH":
                match_candidates.append(candidate)
        best_score = max((candidate["score"] for candidate in match_candidates), default=None)
        top_candidates = [candidate for candidate in match_candidates if candidate["score"] == best_score]
        if len(top_candidates) > 1:
            ambiguous.append({"market": market, "reason": "AMBIGUOUS_MATCH", "candidates": top_candidates})
            continue
        best = top_candidates[0] if top_candidates else None
        if best:
            matched.append(best)
            unmatched_external_ids.discard(best["external_group"]["group_id"])
        else:
            unmatched_pm.append({"market": market, "reason": "NO_PM_EVENT_MATCH"})
    return {"matched": matched, "unmatched_polymarket": unmatched_pm, "unmatched_external": [g for g in groups if g["group_id"] in unmatched_external_ids], "possible_matches": possible, "ambiguous_matches": ambiguous}


def group_provider_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        gid = str(row.get("external_group_id") or "|".join(str(row.get(k, "")) for k in ("provider_event_id", "bookmaker_key", "market_subtype", "line", "map_number")))
        groups.setdefault(gid, []).append(row)
    out = []
    for idx, (gid, group_rows) in enumerate(groups.items(), start=1):
        first = group_rows[0]
        out.append({"group_id": gid or f"esports-ext-{idx}", "rows": group_rows, "event_name": first.get("event_name", ""), "home_team": first.get("home_team", ""), "away_team": first.get("away_team", ""), "start_time": first.get("start_time", ""), "game_title": first.get("game_title", "unknown"), "market_subtype": first.get("market_subtype", "unknown"), "map_number": first.get("map_number", ""), "line": first.get("line", ""), "bookmaker": first.get("bookmaker", "")})
    return out


def score_match(market: dict[str, Any], group: dict[str, Any], *, aliases: dict[str, str], max_time_diff_minutes: int) -> dict[str, Any]:
    pm_sub = str(market.get("market_subtype") or "unknown")
    ext_sub = str(group.get("market_subtype") or "unknown")
    if not subtype_supported(pm_sub) or not subtype_supported(ext_sub):
        return reject("UNSUPPORTED_MARKET_SUBTYPE")
    if str(market.get("game_title") or "unknown") != str(group.get("game_title") or "unknown"):
        return reject("GAME_MISMATCH")
    if pm_sub != ext_sub:
        return reject("MARKET_SUBTYPE_MISMATCH")
    if pm_sub in {"map_winner", "map_handicap"} and str(market.get("map_number") or "") != str(group.get("map_number") or ""):
        return reject("MAP_NUMBER_MISMATCH")
    if pm_sub in {"total_maps", "map_handicap"} and _line(market.get("pm_line") or market.get("line")) != _line(group.get("line")):
        return reject("LINE_MISMATCH")
    if _time_diff_minutes(market.get("start_time") or market.get("end_time"), group.get("start_time")) > max_time_diff_minutes:
        return reject("TIME_MISMATCH")
    team_score = team_match_score(market, group, aliases)
    if team_score < 0.5:
        return reject("TEAM_ALIAS_NEEDED", score=team_score)
    return {"decision": "MATCH", "reason": "MATCH", "score": round((team_score + 1.0) / 2.0, 3), "confidence": "high" if team_score >= 0.9 else "medium"}


def team_match_score(market: dict[str, Any], group: dict[str, Any], aliases: dict[str, str]) -> float:
    raw_text = normalize_team_name(" ".join(str(market.get(k) or "") for k in ("question", "slug", "description")), {})
    text = normalize_team_name(raw_text, aliases)
    home = normalize_team_name(group.get("home_team"), aliases)
    away = normalize_team_name(group.get("away_team"), aliases)
    home_variants = _team_variants(group.get("home_team"), aliases)
    away_variants = _team_variants(group.get("away_team"), aliases)
    home_hit = any(v and (v in raw_text or v in text) for v in home_variants | {home})
    away_hit = any(v and (v in raw_text or v in text) for v in away_variants | {away})
    if home and away and home_hit and away_hit:
        return 1.0
    if home and away and (home_hit or away_hit):
        return 0.49
    return 0.0


def _team_variants(value: Any, aliases: dict[str, str]) -> set[str]:
    raw = normalize_team_name(value, {})
    variants = {raw, normalize_team_name(value, aliases)}
    for key, canonical in aliases.items():
        if canonical in variants or raw == key:
            variants.add(key)
            variants.add(canonical)
    return {v for v in variants if v}


def reject(reason: str, *, score: float = 0.0) -> dict[str, Any]:
    return {"decision": "REJECT", "reason": reason, "score": score, "confidence": "none"}


def _line(value: Any) -> str:
    try:
        if value in (None, ""):
            return ""
        number = float(value)
        return f"{number:.1f}" if number.is_integer() else f"{number:g}"
    except (TypeError, ValueError):
        return ""


def _time_diff_minutes(a: Any, b: Any) -> float:
    da = _parse_dt(a)
    db = _parse_dt(b)
    if not da or not db:
        return 0.0
    return abs((da - db).total_seconds()) / 60.0


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None
