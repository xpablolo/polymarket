"""Football market parsing utilities shared by universe, matching, and reports."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any


def normalize_market_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = text.replace("over/under", "over under").replace("o/u", "o u")
    text = re.sub(r"[’'`]", "", text)
    text = re.sub(r"[^a-z0-9&+./:() -]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_football_market_terms(market: dict[str, Any] | None = None, *, question: str = "", slug: str = "", description: str = "", rules: str = "", market_type: str = "") -> dict[str, Any]:
    """Extract auditable football line/handicap/score metadata from PM text.

    The function intentionally returns ``None`` for values it cannot prove.
    Downstream matching treats missing O/U lines as a hard rejection, because
    matching a 2.5 external total to an unknown PM total is how you get silent
    false positives. Se entiende? The parser is conservative on purpose.
    """
    market = market or {}
    raw_text = " ".join(
        str(value or "")
        for value in (
            question or market.get("question"),
            slug or market.get("slug"),
            description or market.get("description"),
            rules or market.get("rules"),
            market_type or market.get("market_type"),
        )
    )
    normalized = normalize_market_text(raw_text)
    pm_market_type = str(market_type or market.get("market_type") or "").strip()
    pm_line = parse_pm_line(normalized)
    pm_handicap = parse_pm_handicap(normalized)
    score_home, score_away = parse_pm_correct_score(raw_text)
    pm_side = parse_pm_side(raw_text)
    return {
        "pm_market_type": pm_market_type,
        "pm_line": pm_line,
        "pm_handicap": pm_handicap,
        "pm_score_home": score_home,
        "pm_score_away": score_away,
        "pm_side": pm_side,
    }


@dataclass(frozen=True)
class MarketSubtypeResult:
    market_type: str
    market_subtype: str
    subtype_confidence: str
    subtype_reason: str
    period: str
    is_supported_for_external_fair_value: bool
    unsupported_reason: str = ""

    def to_row(self, *, prefix: str = "pm") -> dict[str, Any]:
        return {
            f"{prefix}_market_subtype": self.market_subtype,
            f"{prefix}_subtype_confidence": self.subtype_confidence,
            f"{prefix}_subtype_reason": self.subtype_reason,
            f"{prefix}_period": self.period,
            f"{prefix}_subtype_supported": self.is_supported_for_external_fair_value,
            f"{prefix}_unsupported_reason": self.unsupported_reason,
        }


SUPPORTED_PM_SUBTYPES = {"full_time_team_win", "full_time_draw", "full_time_over_under"}
UNSUPPORTED_SUBTYPE_REASON = {
    "halftime_leader": "HALFTIME_NOT_SUPPORTED",
    "first_half_result": "FIRST_HALF_NOT_SUPPORTED",
    "first_half_total": "FIRST_HALF_NOT_SUPPORTED",
    "second_half_result": "FIRST_HALF_NOT_SUPPORTED",
    "correct_score": "CORRECT_SCORE_NOT_SUPPORTED",
    "spread_handicap": "SPREAD_NOT_SUPPORTED",
    "asian_handicap": "SPREAD_NOT_SUPPORTED",
    "player_market": "PLAYER_MARKET_NOT_SUPPORTED",
    "team_total": "UNSUPPORTED_MARKET_SUBTYPE",
    "both_teams_to_score": "UNSUPPORTED_MARKET_SUBTYPE",
    "to_advance": "TO_ADVANCE_NOT_SUPPORTED",
    "tournament_winner": "TOURNAMENT_MARKET_NOT_SUPPORTED",
    "group_winner": "TOURNAMENT_MARKET_NOT_SUPPORTED",
    "outright": "TOURNAMENT_MARKET_NOT_SUPPORTED",
    "next_goal": "UNSUPPORTED_MARKET_SUBTYPE",
    "unknown": "UNKNOWN_SUBTYPE",
}


def infer_market_type(question: str = "", metadata: dict[str, Any] | None = None) -> str:
    metadata = metadata or {}
    text = normalize_market_text(" ".join(str(value or "") for value in [question, metadata.get("question"), metadata.get("slug"), metadata.get("description"), metadata.get("rules"), metadata.get("market_type")]))
    explicit = str(metadata.get("market_type") or "").strip().lower()
    if _is_draw_question(text) and explicit in {"", "unknown", "match_winner", "1x2", "two_way", "draw"}:
        return "draw"
    if explicit and explicit != "unknown":
        return explicit
    if _has_any(text, ["correct score", "exact score"]):
        return "correct_score"
    if _has_any(text, ["spread", "handicap", "asian handicap"]) or re.search(r"\([+-]\d+(?:\.\d+)?\)", text):
        return "spread"
    if _has_any(text, ["o u", "over under", "total goals"]) or re.search(r"\b(?:over|under)\s+\d+(?:\.\d+)?\b", text):
        return "over_under"
    if _is_draw_question(text):
        return "draw"
    if _has_any(text, ["advance", "qualify", "to progress"]):
        return "to_advance"
    if _has_any(text, ["win the tournament", "win league", "win the league", "outright", "winner of"]):
        return "tournament_winner"
    if _has_any(text, ["win group", "group winner"]):
        return "group_winner"
    if _has_any(text, ["next goal"]):
        return "next_goal"
    if re.search(r"\bwill\s+.+?\s+win\b", text) or _has_any(text, ["match winner", "winning team", "leading at halftime"]):
        return "match_winner"
    return "unknown"


def infer_market_subtype(question: str = "", market_type: str = "", metadata: dict[str, Any] | None = None) -> MarketSubtypeResult:
    metadata = metadata or {}
    inferred_type = infer_market_type(question, {**metadata, "market_type": market_type or metadata.get("market_type", "")})
    text = normalize_market_text(
        " ".join(
            str(value or "")
            for value in [
                question,
                metadata.get("question"),
                metadata.get("slug"),
                metadata.get("description"),
                metadata.get("rules"),
                metadata.get("category"),
                metadata.get("market_type"),
            ]
        )
    )
    subtype = _unsupported_subtype_from_text(text)
    if not subtype:
        if inferred_type == "draw":
            subtype = "full_time_draw"
        elif inferred_type == "over_under":
            subtype = "full_time_over_under"
        elif inferred_type in {"match_winner", "1x2", "two_way"}:
            subtype = "full_time_team_win"
        elif inferred_type == "correct_score":
            subtype = "correct_score"
        elif inferred_type in {"spread", "handicap"}:
            subtype = "spread_handicap"
        elif inferred_type == "to_advance":
            subtype = "to_advance"
        elif inferred_type in {"tournament_winner", "group_winner"}:
            subtype = inferred_type
        elif inferred_type == "next_goal":
            subtype = "next_goal"
        else:
            subtype = "unknown"
    period = _period_for_subtype(subtype, text)
    supported = subtype in SUPPORTED_PM_SUBTYPES
    return MarketSubtypeResult(
        market_type=inferred_type,
        market_subtype=subtype,
        subtype_confidence="high" if subtype != "unknown" else "low",
        subtype_reason=_reason_for_subtype(subtype),
        period=period,
        is_supported_for_external_fair_value=supported,
        unsupported_reason="" if supported else UNSUPPORTED_SUBTYPE_REASON.get(subtype, "UNSUPPORTED_MARKET_SUBTYPE"),
    )


def external_subtype_for_provider_market(provider_market_key: str, market_type: str = "") -> MarketSubtypeResult:
    key = str(provider_market_key or "").strip().lower()
    normalized_type = str(market_type or "").strip().lower()
    if key == "h2h" or normalized_type in {"match_winner", "1x2", "two_way"}:
        return MarketSubtypeResult(normalized_type or "match_winner", "full_time_1x2", "high", "THE_ODDS_API_H2H_FULL_TIME", "full_time", True, "")
    if key == "totals" or normalized_type == "over_under":
        return MarketSubtypeResult("over_under", "full_time_over_under", "high", "THE_ODDS_API_TOTALS_FULL_TIME", "full_time", True, "")
    return MarketSubtypeResult(normalized_type or "unknown", "unknown", "low", "UNSUPPORTED_PROVIDER_MARKET", "unknown", False, "UNSUPPORTED_EXTERNAL_MARKET_SUBTYPE")


def subtype_compatibility(pm: MarketSubtypeResult, external: MarketSubtypeResult) -> tuple[bool, float, str]:
    if not pm.is_supported_for_external_fair_value:
        return False, 0.0, pm.unsupported_reason or "UNSUPPORTED_PM_MARKET_SUBTYPE"
    if not external.is_supported_for_external_fair_value:
        return False, 0.0, external.unsupported_reason or "UNSUPPORTED_EXTERNAL_MARKET_SUBTYPE"
    if external.market_subtype == "full_time_1x2" and pm.market_subtype in {"full_time_team_win", "full_time_draw"}:
        return True, 1.0, ""
    if external.market_subtype == "full_time_over_under" and pm.market_subtype == "full_time_over_under":
        return True, 1.0, ""
    return False, 0.0, "MARKET_SUBTYPE_MISMATCH"


def _unsupported_subtype_from_text(text: str) -> str:
    if re.search(r"\b(leading at halftime|at halftime|half time|half-time|halftime|1st half|first half|ht)\b", text):
        if _has_any(text, ["over", "under", "total"]):
            return "first_half_total"
        if "leading" in text:
            return "halftime_leader"
        return "first_half_result"
    if re.search(r"\b(second half|2nd half)\b", text):
        return "second_half_result"
    if _has_any(text, ["correct score", "exact score"]):
        return "correct_score"
    if _has_any(text, ["player", "goalscorer", "goal scorer", "assists", "shots", "cards", "booked", "yellow card", "red card"]):
        return "player_market"
    if _has_any(text, ["team total", "team goals"]):
        return "team_total"
    if _has_any(text, ["both teams to score", "btts"]):
        return "both_teams_to_score"
    if _has_any(text, ["asian handicap"]):
        return "asian_handicap"
    if _has_any(text, ["spread", "handicap"]) or re.search(r"\([+-]\d+(?:\.\d+)?\)", text):
        return "spread_handicap"
    if _has_any(text, ["to advance", "advance", "qualify", "to qualify"]):
        return "to_advance"
    if _has_any(text, ["win group", "group winner"]):
        return "group_winner"
    if _has_any(text, ["win the tournament", "win tournament", "win the league", "win league", "outright"]):
        return "tournament_winner"
    if _has_any(text, ["next goal"]):
        return "next_goal"
    return ""


def _period_for_subtype(subtype: str, text: str) -> str:
    if subtype in {"halftime_leader", "first_half_result", "first_half_total"}:
        return "first_half"
    if subtype == "second_half_result":
        return "second_half"
    if subtype in SUPPORTED_PM_SUBTYPES or subtype in {"full_time_1x2"}:
        return "full_time"
    return "unknown"


def _reason_for_subtype(subtype: str) -> str:
    if subtype in SUPPORTED_PM_SUBTYPES:
        return "SUPPORTED_FULL_TIME"
    return UNSUPPORTED_SUBTYPE_REASON.get(subtype, "UNSUPPORTED_MARKET_SUBTYPE")


def _has_any(text: str, needles: list[str]) -> bool:
    return any(needle in text for needle in needles)


def _is_draw_question(text: str) -> bool:
    return bool(
        re.search(r"\bend(?:s|ing)?\s+in\s+a\s+draw\b", text)
        or re.search(r"\bfinish(?:es|ing)?\s+(?:in\s+)?a\s+draw\b", text)
        or re.search(r"\bresult\s+(?:to\s+be\s+)?a\s+draw\b", text)
        or re.search(r":\s*draw(?:\s+at\s+full\s+time)?\s*(?:\\?|$)", text)
        or re.fullmatch(r".*\bdraw\s*(?:\\?)", text)
        or re.search(r"\bwill\b.+\bdraw\b", text)
    )


def parse_pm_line(text: str) -> float | None:
    normalized = normalize_market_text(text)
    patterns = [
        r"(?<![a-z0-9])o\s*u\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?<![a-z0-9])over\s*under\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?<![a-z0-9])total\s+goals?\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?<![a-z0-9])goals?\s+total\s*([0-9]+(?:\.[0-9]+)?)",
        r"(?<![a-z0-9])(?:over|under)\s*([0-9]+(?:\.[0-9]+)?)",
        r"([0-9]+(?:\.[0-9]+)?)\s*(?:goals?|total)",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            return _float_or_none(match.group(1))
    return None


def parse_pm_handicap(text: str) -> float | None:
    normalized = normalize_market_text(text)
    patterns = [
        r"(?<![a-z0-9])(?:spread|handicap)\s*:?.*?\(([+-]?[0-9]+(?:\.[0-9]+)?)\)",
        r"(?<![a-z0-9])(?:spread|handicap)\s*:?.*?([+-][0-9]+(?:\.[0-9]+)?)",
        r"\(([+-][0-9]+(?:\.[0-9]+)?)\)",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            return _float_or_none(match.group(1))
    return None


def parse_pm_correct_score(text: str) -> tuple[int | None, int | None]:
    raw = str(text or "")
    patterns = [
        r"(?i)(?:exact|correct)\s+score\s*:?.*?(\d+)\s*[-:]\s*(\d+)",
        r"(?i)(\d+)\s*[-:]\s*(\d+).*?(?:exact|correct)\s+score",
    ]
    for pattern in patterns:
        match = re.search(pattern, raw)
        if match:
            try:
                return int(match.group(1)), int(match.group(2))
            except (TypeError, ValueError):
                return None, None
    return None, None


def parse_pm_side(text: str) -> str:
    normalized = normalize_market_text(text)
    if re.search(r"(?<![a-z0-9])over(?![a-z0-9])", normalized):
        return "Over"
    if re.search(r"(?<![a-z0-9])under(?![a-z0-9])", normalized):
        return "Under"
    return ""


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "MarketSubtypeResult",
    "SUPPORTED_PM_SUBTYPES",
    "UNSUPPORTED_SUBTYPE_REASON",
    "external_subtype_for_provider_market",
    "infer_market_subtype",
    "infer_market_type",
    "normalize_market_text",
    "parse_football_market_terms",
    "parse_pm_correct_score",
    "parse_pm_handicap",
    "parse_pm_line",
    "parse_pm_side",
    "subtype_compatibility",
]
