"""Fair probability resolution for matched football provider groups.

Research-only helper. It derives probabilities from validated external odds rows;
it never calls network or trading/execution code.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from pm_sports.data.football_market_parsing import external_subtype_for_provider_market, infer_market_subtype, parse_football_market_terms, subtype_compatibility
from pm_sports.math.odds_math import decimal_to_probability, normalize_external_market_type
from pm_sports.research.football_matching import normalize_team_name, normalize_text

DIRECT_OUTCOME_FOUND = "DIRECT_OUTCOME_FOUND"
COMPLEMENT_DERIVED_FROM_GROUP = "COMPLEMENT_DERIVED_FROM_GROUP"
EXTERNAL_OUTCOME_NOT_FOUND = "EXTERNAL_OUTCOME_NOT_FOUND"
GROUP_INVALID = "GROUP_INVALID"
GROUP_INCOMPLETE = "GROUP_INCOMPLETE"
COMPLEMENT_NOT_ALLOWED = "COMPLEMENT_NOT_ALLOWED"
UNSUPPORTED_MARKET_TYPE = "UNSUPPORTED_MARKET_TYPE"
MISSING_IMPLIED_PROB = "MISSING_IMPLIED_PROB"
MARKET_SUBTYPE_MISMATCH = "MARKET_SUBTYPE_MISMATCH"
UNSUPPORTED_PM_MARKET_SUBTYPE = "UNSUPPORTED_PM_MARKET_SUBTYPE"
UNSUPPORTED_EXTERNAL_MARKET_SUBTYPE = "UNSUPPORTED_EXTERNAL_MARKET_SUBTYPE"


@dataclass(frozen=True)
class FairProbabilityResult:
    fair_prob: float | None
    fair_prob_source: str
    fair_prob_derivation_status: str
    fair_prob_missing_reason: str = ""
    direct_external_outcome: str = ""
    complement_base_outcome: str = ""
    group_outcomes_available: str = ""
    external_group_id: str = ""
    group_valid: bool = False
    bookmaker: str = ""
    bookmaker_overround: float | None = None
    implied_prob_raw: float | None = None
    implied_prob_devigged: float | None = None
    decimal_odds: float | None = None
    external_outcome: str = ""
    warning: str = ""

    def to_row(self) -> dict[str, Any]:
        return asdict(self)


def resolve_fair_probability(
    *,
    market: dict[str, Any],
    snapshot: dict[str, Any],
    external_group: dict[str, Any] | None = None,
    external_rows: list[dict[str, Any]] | None = None,
    aliases: dict[str, str] | None = None,
) -> FairProbabilityResult:
    aliases = aliases or {}
    rows = [dict(row) for row in (external_rows or (external_group or {}).get("rows") or [])]
    group_id = str((external_group or {}).get("group_id") or (rows[0].get("external_group_id") if rows else "") or "")
    outcomes_available = ";".join(str(row.get("outcome") or "") for row in rows if str(row.get("outcome") or ""))
    market_type = normalize_external_market_type(str((external_group or {}).get("market_type") or (rows[0].get("market_type") if rows else "") or market.get("market_type") or ""))
    bookmaker = str((external_group or {}).get("bookmaker") or (rows[0].get("bookmaker") if rows else "") or "")
    pm_subtype = infer_market_subtype(str(market.get("question") or snapshot.get("question") or ""), str(market.get("market_type") or ""), market)
    external_subtype = external_subtype_for_provider_market(
        str((external_group or {}).get("provider_market_key") or (rows[0].get("provider_market_key") if rows else "")),
        market_type,
    )
    if (external_group or {}).get("external_market_subtype") == "full_time_1x2" or (rows and rows[0].get("external_market_subtype") == "full_time_1x2"):
        external_subtype = external_subtype_for_provider_market("h2h", market_type)
    elif (external_group or {}).get("external_market_subtype") == "full_time_over_under" or (rows and rows[0].get("external_market_subtype") == "full_time_over_under"):
        external_subtype = external_subtype_for_provider_market("totals", market_type)
    subtype_match, _score, subtype_reason = subtype_compatibility(pm_subtype, external_subtype)
    if not subtype_match:
        reason = subtype_reason or MARKET_SUBTYPE_MISMATCH
        if reason == "CORRECT_SCORE_NOT_SUPPORTED":
            reason = UNSUPPORTED_MARKET_TYPE
        return _missing(reason, market_type, group_id, outcomes_available, bookmaker, group_valid=False)
    prepared = _prepare_group(rows)
    group_valid, group_warning = _group_validity(prepared, market_type)
    if not rows:
        return _missing(EXTERNAL_OUTCOME_NOT_FOUND, market_type, group_id, outcomes_available, bookmaker, group_valid=False)
    if market_type not in {"match_winner", "1x2", "two_way", "draw", "over_under"}:
        return _missing(UNSUPPORTED_MARKET_TYPE, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=group_valid)
    if not group_valid:
        reason = GROUP_INCOMPLETE if "INCOMPLETE" in group_warning else GROUP_INVALID
        return _missing(reason, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=False)

    target = _target_base_outcome(market, snapshot, market_type, aliases=aliases)
    if not target:
        return _missing(UNSUPPORTED_MARKET_TYPE, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=group_valid)
    target_outcome, wants_complement = target
    if market_type == "over_under":
        if not _line_matches(market, prepared):
            return _missing(EXTERNAL_OUTCOME_NOT_FOUND, market_type, group_id, outcomes_available, bookmaker, warning="OVER_UNDER_LINE_MISMATCH", group_valid=group_valid)
    direct = _find_outcome(target_outcome, prepared, aliases=aliases)
    if direct is None:
        return _missing(EXTERNAL_OUTCOME_NOT_FOUND, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=group_valid)
    if wants_complement:
        if not _complement_allowed(market_type, prepared):
            return _missing(COMPLEMENT_NOT_ALLOWED, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=group_valid, complement_base_outcome=str(direct.get("outcome") or ""))
        prob = _float_or_none(direct.get("implied_prob_devigged"))
        raw = _float_or_none(direct.get("implied_prob_raw"))
        if prob is None:
            return _missing(MISSING_IMPLIED_PROB, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=group_valid, complement_base_outcome=str(direct.get("outcome") or ""))
        return FairProbabilityResult(
            fair_prob=max(0.0, min(1.0, 1.0 - prob)),
            fair_prob_source="COMPLEMENT_OF_EXTERNAL_OUTCOME",
            fair_prob_derivation_status=COMPLEMENT_DERIVED_FROM_GROUP,
            direct_external_outcome="",
            complement_base_outcome=str(direct.get("outcome") or ""),
            group_outcomes_available=outcomes_available,
            external_group_id=group_id,
            group_valid=True,
            bookmaker=str(direct.get("bookmaker") or bookmaker),
            bookmaker_overround=_float_or_none(direct.get("bookmaker_overround") or direct.get("overround")),
            implied_prob_raw=(None if raw is None else max(0.0, min(1.0, 1.0 - raw))),
            implied_prob_devigged=max(0.0, min(1.0, 1.0 - prob)),
            decimal_odds=None,
            external_outcome=f"NOT {direct.get('outcome', '')}".strip(),
            warning=group_warning,
        )
    prob = _float_or_none(direct.get("implied_prob_devigged"))
    if prob is None:
        return _missing(MISSING_IMPLIED_PROB, market_type, group_id, outcomes_available, bookmaker, warning=group_warning, group_valid=group_valid, direct_external_outcome=str(direct.get("outcome") or ""))
    return FairProbabilityResult(
        fair_prob=prob,
        fair_prob_source="DIRECT_EXTERNAL_OUTCOME",
        fair_prob_derivation_status=DIRECT_OUTCOME_FOUND,
        direct_external_outcome=str(direct.get("outcome") or ""),
        group_outcomes_available=outcomes_available,
        external_group_id=group_id,
        group_valid=True,
        bookmaker=str(direct.get("bookmaker") or bookmaker),
        bookmaker_overround=_float_or_none(direct.get("bookmaker_overround") or direct.get("overround")),
        implied_prob_raw=_float_or_none(direct.get("implied_prob_raw")),
        implied_prob_devigged=prob,
        decimal_odds=_float_or_none(direct.get("decimal_odds")),
        external_outcome=str(direct.get("outcome") or ""),
        warning=group_warning,
    )


def _prepare_group(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw_probs: list[float | None] = []
    for row in rows:
        raw = _float_or_none(row.get("implied_prob_raw"))
        if raw is None:
            odds = _float_or_none(row.get("decimal_odds"))
            raw = decimal_to_probability(odds) if odds and odds > 1.0 else None
        raw_probs.append(raw)
    total = sum(prob for prob in raw_probs if prob is not None)
    out = []
    for row, raw in zip(rows, raw_probs):
        item = dict(row)
        if raw is not None:
            item["implied_prob_raw"] = raw
        if _float_or_none(item.get("implied_prob_devigged")) is None and raw is not None and total > 0:
            item["implied_prob_devigged"] = raw / total
        if _float_or_none(item.get("overround")) is None and total > 0:
            item["overround"] = total - 1.0
            item["bookmaker_overround"] = total - 1.0
        out.append(item)
    return out


def _group_validity(rows: list[dict[str, Any]], market_type: str) -> tuple[bool, str]:
    if not rows:
        return False, "MARKET_GROUP_INCOMPLETE"
    if any(_float_or_none(row.get("implied_prob_devigged")) is None for row in rows):
        return False, MISSING_IMPLIED_PROB
    outcomes = {normalize_text(str(row.get("outcome") or "")) for row in rows if str(row.get("outcome") or "")}
    if market_type in {"1x2", "match_winner"} and "draw" in outcomes:
        team_like = [outcome for outcome in outcomes if outcome != "draw"]
        return (len(team_like) >= 2, "" if len(team_like) >= 2 else "MARKET_GROUP_INCOMPLETE")
    if market_type in {"match_winner", "two_way", "draw", "over_under"}:
        return (len(outcomes) >= 2, "" if len(outcomes) >= 2 else "MARKET_GROUP_INCOMPLETE")
    return False, UNSUPPORTED_MARKET_TYPE


def _target_base_outcome(market: dict[str, Any], snapshot: dict[str, Any], market_type: str, *, aliases: dict[str, str]) -> tuple[str, bool] | None:
    outcome = normalize_text(str(snapshot.get("outcome") or ""), aliases)
    outcome_team = normalize_team_name(str(snapshot.get("outcome") or ""), aliases)
    parsed = parse_football_market_terms(market)
    question_raw = normalize_text(str(market.get("question") or snapshot.get("question") or ""), {})
    question = normalize_text(str(market.get("question") or snapshot.get("question") or ""), aliases)
    if market_type == "over_under":
        snapshot_side = normalize_text(str(snapshot.get("outcome") or ""), aliases)
        if snapshot_side in {"over", "under"}:
            return snapshot_side, False
        side = normalize_text(str(parsed.get("pm_side") or ""), aliases)
        if side in {"over", "under"}:
            return side, outcome in {"no", "n"}
        if "over" in question:
            return "over", outcome in {"no", "n"}
        if "under" in question:
            return "under", outcome in {"no", "n"}
        return None
    if "draw" in question or normalize_external_market_type(str(market.get("market_type") or "")) == "draw":
        return "draw", outcome in {"no", "n"}
    base = _team_from_question(question_raw, aliases)
    if base:
        return base, outcome in {"no", "n"}
    if outcome not in {"yes", "y", "no", "n"}:
        return outcome_team or outcome, False
    return None


def _team_from_question(question: str, aliases: dict[str, str]) -> str:
    patterns = [
        r"^will\s+(.+?)\s+(?:fc\s+)?win\b",
        r"^will\s+(.+?)\s+(?:fc\s+)?beat\b",
        r"^(.+?)\s+leading\s+at\s+halftime\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, question)
        if match:
            return normalize_team_name(match.group(1), aliases)
    return ""


def _find_outcome(target: str, rows: list[dict[str, Any]], *, aliases: dict[str, str]) -> dict[str, Any] | None:
    target_team = normalize_team_name(target, aliases)
    target_text = normalize_text(target, aliases)
    for row in rows:
        if normalize_team_name(str(row.get("outcome") or ""), aliases) == target_team:
            return row
    for row in rows:
        if normalize_text(str(row.get("outcome") or ""), aliases) == target_text:
            return row
    return None


def _line_matches(market: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    parsed = parse_football_market_terms(market)
    pm_line = _float_or_none(parsed.get("pm_line") or market.get("pm_line"))
    if pm_line is None:
        return False
    for row in rows:
        external_line = _float_or_none(row.get("line"))
        if external_line is None or abs(external_line - pm_line) > 0.01:
            return False
    return True


def _complement_allowed(market_type: str, rows: list[dict[str, Any]]) -> bool:
    if market_type in {"1x2", "match_winner", "two_way", "draw", "over_under"}:
        return len(rows) >= 2
    return False


def _missing(reason: str, market_type: str, group_id: str, outcomes: str, bookmaker: str, *, warning: str = "", group_valid: bool = False, direct_external_outcome: str = "", complement_base_outcome: str = "") -> FairProbabilityResult:
    return FairProbabilityResult(
        fair_prob=None,
        fair_prob_source="UNSUPPORTED" if reason in {UNSUPPORTED_MARKET_TYPE, UNSUPPORTED_PM_MARKET_SUBTYPE, UNSUPPORTED_EXTERNAL_MARKET_SUBTYPE, MARKET_SUBTYPE_MISMATCH, "HALFTIME_NOT_SUPPORTED", "FIRST_HALF_NOT_SUPPORTED", "CORRECT_SCORE_NOT_SUPPORTED", "SPREAD_NOT_SUPPORTED", "PLAYER_MARKET_NOT_SUPPORTED"} else "MISSING",
        fair_prob_derivation_status="MISSING",
        fair_prob_missing_reason=reason,
        direct_external_outcome=direct_external_outcome,
        complement_base_outcome=complement_base_outcome,
        group_outcomes_available=outcomes,
        external_group_id=group_id,
        group_valid=group_valid,
        bookmaker=bookmaker,
        warning=warning,
    )


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "FairProbabilityResult",
    "resolve_fair_probability",
    "DIRECT_OUTCOME_FOUND",
    "COMPLEMENT_DERIVED_FROM_GROUP",
    "EXTERNAL_OUTCOME_NOT_FOUND",
    "GROUP_INVALID",
    "GROUP_INCOMPLETE",
    "COMPLEMENT_NOT_ALLOWED",
    "UNSUPPORTED_MARKET_TYPE",
    "MISSING_IMPLIED_PROB",
]
