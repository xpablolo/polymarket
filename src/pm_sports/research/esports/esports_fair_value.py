"""Esports fair-value and fee-aware preview metadata. No broker/execution."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.research.esports.esports_matching import match_esports_markets
from pm_sports.research.esports.esports_market_parsing import normalize_team_name
from pm_sports.research.esports.esports_reports import markdown_table, write_report_bundle

SUPPORTED = {"series_winner", "total_maps", "map_winner", "map_handicap"}


def build_esports_fair_value_rows(markets: list[dict[str, Any]], orderbooks: list[dict[str, Any]], provider_rows: list[dict[str, Any]], config: EffectiveConfig, *, match_result: dict[str, list[dict[str, Any]]] | None = None, aliases: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    match_result = match_result or match_esports_markets(markets, provider_rows, aliases=aliases or {})
    books_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for book in orderbooks:
        books_by_market[str(book.get("market_id") or "")].append(book)
    rows: list[dict[str, Any]] = []
    for match in match_result.get("matched", []):
        market = match["market"]
        group = match["external_group"]
        for book in books_by_market.get(str(market.get("market_id") or ""), [_empty_book(market)]):
            fair = resolve_esports_fair_probability(market, book, group["rows"], aliases=aliases or {})
            rows.append(_preview_row(market, book, group, match, fair, config))
    for item in match_result.get("unmatched_polymarket", []):
        market = item.get("market", {})
        for book in books_by_market.get(str(market.get("market_id") or ""), [_empty_book(market)]):
            rows.append(_preview_row(market, book, {}, {"decision": "NO_MATCH", "reason": item.get("reason")}, {"fair_prob": "", "fair_prob_source": "UNSUPPORTED", "reason": item.get("reason", "NO_PM_EVENT_MATCH")}, config))
    return rows, match_result


def resolve_esports_fair_probability(market: dict[str, Any], book: dict[str, Any], provider_group_rows: list[dict[str, Any]], *, aliases: dict[str, str] | None = None) -> dict[str, Any]:
    subtype = str(market.get("market_subtype") or "unknown")
    if subtype not in SUPPORTED:
        return {"fair_prob": "", "fair_prob_source": "UNSUPPORTED", "reason": "UNSUPPORTED_MARKET_SUBTYPE"}
    if subtype == "map_handicap" and any(row.get("warning") for row in provider_group_rows):
        return {"fair_prob": "", "fair_prob_source": "UNSUPPORTED", "reason": "AMBIGUOUS_PROVIDER_MARKET"}
    outcome = str(book.get("outcome") or book.get("outcome_name") or "").strip()
    if not outcome:
        outcomes = market.get("outcomes") or []
        token_ids = market.get("clobTokenIds") or []
        try:
            idx = list(token_ids).index(book.get("token_id"))
            outcome = str(outcomes[idx])
        except Exception:
            outcome = "Yes"
    if subtype in {"total_maps"}:
        wanted = outcome.lower()
        row = next((r for r in provider_group_rows if str(r.get("outcome") or "").lower() == wanted and _same_line(r.get("line"), market.get("pm_line") or market.get("line"))), None)
        if row:
            return {"fair_prob": _prob(row), "fair_prob_source": "DIRECT_EXTERNAL_OUTCOME", "external_outcome": row.get("outcome"), "reason": ""}
        return {"fair_prob": "", "fair_prob_source": "UNSUPPORTED", "reason": "LINE_MISMATCH"}
    # YES direct / NO complement for winner-style binary PM markets.
    team = _team_from_question(market, aliases or {})
    direct = next((r for r in provider_group_rows if normalize_team_name(r.get("outcome"), aliases or {}) == team and _prob(r) not in (None, "")), None)
    if outcome.lower() == "yes" and direct:
        return {"fair_prob": _prob(direct), "fair_prob_source": "DIRECT_EXTERNAL_OUTCOME", "external_outcome": direct.get("outcome"), "reason": ""}
    if outcome.lower() == "no" and direct and _group_complete(provider_group_rows):
        return {"fair_prob": max(0.0, min(1.0, 1.0 - float(_prob(direct)))), "fair_prob_source": "COMPLEMENT_OF_EXTERNAL_OUTCOME", "external_outcome": f"NOT {direct.get('outcome')}", "reason": ""}
    provider = next((r for r in provider_group_rows if normalize_team_name(r.get("outcome"), aliases or {}) == normalize_team_name(outcome, aliases or {})), None)
    if provider:
        return {"fair_prob": _prob(provider), "fair_prob_source": "DIRECT_EXTERNAL_OUTCOME", "external_outcome": provider.get("outcome"), "reason": ""}
    return {"fair_prob": "", "fair_prob_source": "UNSUPPORTED", "reason": "OUTCOME_MISMATCH"}


def save_esports_fair_value_report(rows: list[dict[str, Any]], match_result: dict[str, list[dict[str, Any]]], config: EffectiveConfig, *, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
    metrics = {"rows": len(rows), "matched": len(match_result.get("matched", [])), "would_open_buy": sum(1 for r in rows if r.get("paper_preview_action") == "WOULD_OPEN_BUY"), "unsupported": sum(1 for r in rows if r.get("rejection_reason"))}
    md = "\n".join(["# Esports fair value preview (research-only)", *[f"{k}: `{v}`" for k, v in metrics.items()], "", markdown_table(rows[:40], ["question", "outcome", "market_subtype", "fair_prob", "best_ask", "net_edge_after_fee", "paper_preview_action", "rejection_reason"]), "", "Safety: fee-aware preview metadata only; execution components are not used; no orders."])
    paths = write_report_bundle(prefix="esports_fair_value_preview", rows=rows, markdown=md, raw_payload={"match_counts": {k: len(v) for k, v in match_result.items()}}, config=config, parameters={**(parameters or {}), "source_endpoints": []}, metrics=metrics, processed_latest_name="esports_fair_value_preview_latest.csv")
    return {"rows": rows, "metrics": metrics, "paths": paths}


def _preview_row(market: dict[str, Any], book: dict[str, Any], group: dict[str, Any], match: dict[str, Any], fair: dict[str, Any], config: EffectiveConfig) -> dict[str, Any]:
    fair_prob = _to_float(fair.get("fair_prob"))
    best_ask = _to_float(book.get("best_ask"))
    fee = float(getattr(config, "fees_default_taker_fee_rate", 0.0) or getattr(config, "fee_rate_default", 0.0) or 0.0)
    gross = fair_prob - best_ask if fair_prob is not None and best_ask is not None else None
    net = gross - fee if gross is not None else None
    action = "WOULD_OPEN_BUY" if net is not None and net >= float(config.paper_preview_min_net_edge_after_fee) else "NO_ACTION"
    reason = fair.get("reason") or ("EDGE_BELOW_THRESHOLD" if action == "NO_ACTION" else "RESEARCH_PREVIEW_ONLY")
    return {"question": market.get("question", ""), "outcome": book.get("outcome") or book.get("outcome_name") or "", "market_id": market.get("market_id", ""), "token_id": book.get("token_id", ""), "game_title": market.get("game_title", ""), "market_subtype": market.get("market_subtype", ""), "map_number": market.get("map_number", ""), "pm_line": market.get("pm_line", ""), "external_event_name": group.get("event_name", ""), "bookmaker": group.get("bookmaker", ""), "fair_prob": fair.get("fair_prob", ""), "fair_prob_source": fair.get("fair_prob_source", ""), "best_bid": book.get("best_bid", ""), "best_ask": book.get("best_ask", ""), "gross_edge": gross if gross is not None else "", "estimated_fee_per_share": fee, "net_edge_after_fee": net if net is not None else "", "paper_preview_action": action, "paper_preview_reason": reason, "rejection_reason": "" if fair_prob is not None else reason, "match_decision": match.get("decision", ""), "match_reason": match.get("reason", "")}


def _prob(row: dict[str, Any]) -> float | str:
    value = row.get("devig_prob_by_bookmaker")
    if value in (None, ""):
        odds = _to_float(row.get("decimal_odds"))
        return 1.0 / odds if odds and odds > 1 else ""
    return float(value)


def _group_complete(rows: list[dict[str, Any]]) -> bool:
    return len({str(r.get("outcome") or "") for r in rows}) >= 2


def _same_line(a: Any, b: Any) -> bool:
    fa = _to_float(a); fb = _to_float(b)
    return fa is not None and fb is not None and abs(fa - fb) < 1e-9


def _to_float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _team_from_question(market: dict[str, Any], aliases: dict[str, str]) -> str:
    question = str(market.get("question") or "")
    for sep in (" win", " beat", " to win"):
        if sep in question.lower():
            return normalize_team_name(question.lower().split(sep)[0].replace("will", ""), aliases)
    return normalize_team_name(question, aliases)


def _empty_book(market: dict[str, Any]) -> dict[str, Any]:
    return {"market_id": market.get("market_id", ""), "token_id": "", "outcome": "", "best_bid": "", "best_ask": ""}
