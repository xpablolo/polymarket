"""Conservative esports market parsing.

Research-only helpers. No network, auth, wallet, broker, or orders.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# Keep this broad enough for discovery, then subtype/support rules decide whether
# a market can be matched. Discovery without taxonomy is a metal detector, not a
# trading signal. CONCEPTS > CODE, loco.
GAME_KEYWORDS = {
    "esports", "e-sports", "cs2", "cs:go", "csgo", "counter-strike", "counter strike",
    "league of legends", "lol", "valorant", "dota", "dota 2", "rocket league",
    "call of duty", "cod", "overwatch", "starcraft", "starcraft ii",
    "honor of kings", "hok", "wild rift",
}
TOURNAMENT_KEYWORDS = {
    "blast", "esl", "iem", "pgl", "major", "vct", "valorant champions",
    "lck", "lpl", "lec", "lcs", "msi", "worlds", "the international", "ti",
    "dreamleague", "cdl", "rlcs",
}
ESPORTS_KEYWORDS = GAME_KEYWORDS | TOURNAMENT_KEYWORDS
FALSE_POSITIVE_TERMS = {"bundesliga", "premier league", "presidential", "president", "election", "congress"}
AMBIGUOUS_TOURNAMENT_TERMS = {"major", "ti", "worlds"}
GAME_ALIASES = {
    "counter-strike": "counter_strike",
    "counter strike": "counter_strike",
    "cs:go": "counter_strike",
    "csgo": "counter_strike",
    "cs2": "counter_strike",
    "league of legends": "league_of_legends",
    "wild rift": "league_of_legends",
    " lol ": "league_of_legends",
    "dota 2": "dota2",
    "dota": "dota2",
    "valorant": "valorant",
    "rocket league": "rocket_league",
    "call of duty": "call_of_duty",
    " cod ": "call_of_duty",
    "overwatch": "overwatch",
    "starcraft ii": "starcraft",
    "starcraft": "starcraft",
    "honor of kings": "honor_of_kings",
    " hok ": "honor_of_kings",
    "blast": "counter_strike",
    "iem": "counter_strike",
    "esl": "counter_strike",
    "pgl": "counter_strike",
    "vct": "valorant",
    "valorant champions": "valorant",
    "lck": "league_of_legends",
    "lpl": "league_of_legends",
    "lec": "league_of_legends",
    "lcs": "league_of_legends",
    "msi": "league_of_legends",
    "worlds": "league_of_legends",
    "the international": "dota2",
    "dreamleague": "dota2",
    "cdl": "call_of_duty",
    "rlcs": "rocket_league",
}
SUPPORTED_SUBTYPES = {"series_winner", "map_winner", "total_maps", "map_handicap"}
UNSUPPORTED_SUBTYPES = {"player_props", "first_blood", "round_props", "pistol_round", "correct_score", "tournament_winner", "outright", "unknown"}


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9+.#:'/-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_team_name(value: Any, aliases: dict[str, str] | None = None) -> str:
    text = normalize_text(value)
    text = re.sub(r"\b(team|gaming|esports|e sports|club)\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    aliases = aliases or {}
    return aliases.get(text, text)


def contains_term(haystack: str, term: str) -> bool:
    normalized = normalize_text(term)
    if not normalized:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(normalized)}(?![a-z0-9])", haystack) is not None


def esports_keyword_hits(*parts: Any) -> dict[str, list[str]]:
    fields = [normalize_text(part) for part in parts if part not in (None, "")]
    joined = " ".join(fields)
    return {
        "games": sorted(term for term in GAME_KEYWORDS if contains_term(joined, term)),
        "tournaments": sorted(term for term in TOURNAMENT_KEYWORDS if contains_term(joined, term)),
        "false_positive_terms": sorted(term for term in FALSE_POSITIVE_TERMS if contains_term(joined, term)),
    }


def is_esports_text(*parts: Any) -> bool:
    hits = esports_keyword_hits(*parts)
    if not (hits["games"] or hits["tournaments"]):
        return False
    if hits["false_positive_terms"] and not hits["games"]:
        return False
    if hits["tournaments"] and not hits["games"] and set(hits["tournaments"]).issubset(AMBIGUOUS_TOURNAMENT_TERMS):
        return False
    return True


def infer_game_title(*parts: Any) -> str:
    haystack = f" {normalize_text(' '.join(str(part or '') for part in parts))} "
    for needle, canonical in sorted(GAME_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if needle.startswith(" "):
            if needle in haystack:
                return canonical
        elif contains_term(haystack, needle):
            return canonical
    return "unknown"


def infer_map_number(*parts: Any) -> str:
    text = normalize_text(" ".join(str(part or "") for part in parts))
    match = re.search(r"\bmap\s*(\d+)\b", text)
    return match.group(1) if match else ""


def infer_line(*parts: Any) -> str:
    text = normalize_text(" ".join(str(part or "") for part in parts))
    match = re.search(r"(?:over|under|total|maps?|rounds?|handicap|spread)\s*([+-]?\d+(?:\.\d+)?)", text)
    if not match:
        match = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", text)
    return _format_line(match.group(1)) if match else ""


def infer_handicap(*parts: Any) -> str:
    text = normalize_text(" ".join(str(part or "") for part in parts))
    match = re.search(r"(?<![a-z0-9])([+-]\d+(?:\.\d+)?)(?![a-z0-9])", text)
    return _format_line(match.group(1)) if match else ""


def infer_market_subtype(*parts: Any, provider_market_key: str = "", outcomes: list[Any] | None = None) -> str:
    text = normalize_text(" ".join(str(part or "") for part in parts))
    key = normalize_text(provider_market_key).replace(" ", "_")
    outcome_text = normalize_text(" ".join(str(item or "") for item in outcomes or []))
    if "first blood" in text:
        return "first_blood"
    if "pistol" in text:
        return "pistol_round"
    if any(term in text for term in ("player", "kills", "assists", "headshots", "aces")):
        return "player_props"
    if "round" in text:
        return "round_props"
    if any(term in text for term in ("correct score", "exact score", "scoreline")):
        return "correct_score"
    if any(term in text for term in ("tournament winner", "outright", "champion", "win the tournament")):
        return "tournament_winner"
    if "map winner" in text or re.search(r"\bmap\s*\d+\s*(winner|moneyline|win)\b", text) or re.search(r"\bmap\s*\d+\b", text) and "winner" in text:
        return "map_winner"
    if key == "totals" or any(term in text for term in ("total maps", "maps total")) or ({"over", "under"} & set(outcome_text.split()) and "round" not in text):
        return "total_maps"
    if key == "spreads" or any(term in text for term in ("map handicap", "maps handicap", "handicap", "spread")) or re.search(r"(?<![a-z0-9])[+-]1\.5(?![a-z0-9])", text):
        return "map_handicap"
    if key == "h2h" or any(term in text for term in ("bo3", "bo5", "best of", "series winner", "match winner", "winner", "moneyline", "to win the match", " beat ", " to beat ")):
        if "map" not in text:
            return "series_winner"
    return "unknown"


def provider_subtype(provider_market_key: str, *, outcome: str = "", point: Any = None) -> tuple[str, str]:
    key = normalize_text(provider_market_key).replace(" ", "_")
    if key == "h2h":
        return "series_winner", ""
    if key == "totals":
        return "total_maps", "" if point not in (None, "") else "AMBIGUOUS_PROVIDER_MARKET"
    if key == "spreads":
        return "map_handicap", "AMBIGUOUS_PROVIDER_MARKET"
    return "unknown", "UNSUPPORTED_PROVIDER_MARKET"


def parse_esports_market(raw: dict[str, Any], *, event: dict[str, Any] | None = None) -> dict[str, Any]:
    event = event or {}
    question = str(raw.get("question") or raw.get("title") or raw.get("name") or "")
    slug = str(raw.get("slug") or raw.get("marketSlug") or "")
    description = str(raw.get("description") or raw.get("rules") or raw.get("resolutionCriteria") or event.get("description") or "")
    rules = str(raw.get("rules") or event.get("rules") or "")
    title = str(event.get("title") or event.get("name") or "")
    category = str(raw.get("category") or event.get("category") or "")
    tags = raw.get("tags") or event.get("tags") or []
    tag_text = " ".join(str(item.get("label") or item.get("name") or item.get("slug") or item) if isinstance(item, dict) else str(item) for item in tags if item is not None)
    outcomes = raw.get("outcomes") if isinstance(raw.get("outcomes"), list) else []
    parts = [question, slug, description, rules, title, category, tag_text, " ".join(str(x) for x in outcomes)]
    subtype = infer_market_subtype(*parts, outcomes=outcomes)
    game = infer_game_title(*parts)
    hits = esports_keyword_hits(*parts)
    return {
        "game_title": game,
        "market_type": "esports",
        "market_subtype": subtype,
        "map_number": infer_map_number(*parts),
        "line": infer_line(*parts),
        "handicap": infer_handicap(*parts),
        "is_esports": is_esports_text(*parts),
        "keyword_hits": hits,
        "rejection_reason": "" if subtype_supported(subtype) else f"UNSUPPORTED_SUBTYPE:{subtype}",
    }


def subtype_supported(subtype: str) -> bool:
    return str(subtype or "") in SUPPORTED_SUBTYPES


def _format_line(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{number:.1f}" if number.is_integer() else f"{number:g}"
