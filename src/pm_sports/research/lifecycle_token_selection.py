"""Token selection and paper-readiness preview helpers for provider-real lifecycle runs."""

from __future__ import annotations

from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.research.ws_token_selection import load_executable_football_tokens

DEFAULT_PREVIEW_NOTIONAL = 10.0


def select_lifecycle_tokens(
    *,
    fair_value_rows: list[dict[str, Any]],
    orderbooks: list[dict[str, Any]],
    config: EffectiveConfig,
    data_dir: str,
    max_tokens: int,
    include_research_candidates: bool,
    track_high_confidence: bool,
    fallback_executable: bool,
) -> dict[str, Any]:
    orderbook_by_token = {str(row.get("token_id") or ""): row for row in orderbooks}
    rows: list[dict[str, Any]] = []
    for row in fair_value_rows:
        token = str(row.get("token_id") or "").strip()
        if not token:
            continue
        source = ""
        no_action = False
        if _truthy(row.get("eligible_for_paper")) and _truthy(row.get("candidate_buy")):
            source = "ELIGIBLE_FOR_PAPER"
        elif include_research_candidates and _truthy(row.get("candidate_buy")) and fair_probability(row) is not None:
            source = "RESEARCH_CANDIDATE_BUY"
        elif track_high_confidence and (row.get("match_decision") == "MATCH_HIGH_CONFIDENCE" or str(row.get("match_confidence") or "").lower() == "high"):
            if _truthy(row.get("candidate_sell")):
                no_action = True
            source = "HIGH_CONFIDENCE_FAIR_VALUE_TRACKING" if fair_probability(row) is not None else "HIGH_CONFIDENCE_BOOK_HEALTH"
        if not source:
            continue
        book = orderbook_by_token.get(token, {})
        rows.append(_selection_row(row, book, source, no_action=no_action, config=config))
    if not rows and fallback_executable:
        executable, considered = load_executable_football_tokens(data_dir, config)
        rows = [dict(row, selection_source="EXECUTABLE_FALLBACK", paper_preview_action="WOULD_NOT_TRADE", paper_preview_reason="BOOK_HEALTH_ONLY", lifecycle_mode="BOOK_HEALTH_ONLY") for row in executable]
        return {"tokens": _dedupe_limit(rows, max_tokens), "selection_rows": considered, "selection_source_counts": {"EXECUTABLE_FALLBACK": min(len(executable), max_tokens)}, "fallback_used": True}
    selected = _dedupe_limit(rows, max_tokens)
    return {"tokens": selected, "selection_rows": rows, "selection_source_counts": _counts(selected, "selection_source"), "fallback_used": False}


def _selection_row(row: dict[str, Any], book: dict[str, Any], source: str, *, no_action: bool, config: EffectiveConfig) -> dict[str, Any]:
    token = str(row.get("token_id") or "")
    best_bid = _float_or_none(book.get("best_bid") if book else row.get("best_bid"))
    best_ask = _float_or_none(book.get("best_ask") if book else row.get("best_ask"))
    spread = _float_or_none(book.get("spread") if book else row.get("spread"))
    if spread is None and best_bid is not None and best_ask is not None:
        spread = best_ask - best_bid
    depth = _float_or_none(book.get("depth_top") if book else row.get("depth_top"))
    fair_prob = fair_probability(row)
    base = {
        "token_id": token,
        "market_id": str(row.get("market_id") or ""),
        "question": str(row.get("question") or ""),
        "outcome": str(row.get("outcome") or ""),
        "selection_source": source,
        "selection_status": "SELECTED",
        "selection_reason": source,
        "candidate_buy": row.get("candidate_buy", ""),
        "candidate_sell": row.get("candidate_sell", ""),
        "eligible_for_paper": row.get("eligible_for_paper", ""),
        "review_status": row.get("review_status", ""),
        "paper_action_approval": row.get("paper_action_approval", ""),
        "match_decision": row.get("match_decision", ""),
        "match_confidence": row.get("match_confidence", ""),
        "pm_market_subtype": row.get("pm_market_subtype", ""),
        "external_market_subtype": row.get("external_market_subtype", ""),
        "subtype_match": row.get("subtype_match", ""),
        "subtype_rejection_reason": row.get("subtype_rejection_reason", ""),
        "pm_subtype_supported": row.get("pm_subtype_supported", ""),
        "external_subtype_supported": row.get("external_subtype_supported", ""),
        "pm_unsupported_reason": row.get("pm_unsupported_reason", ""),
        "fair_prob": fair_prob if fair_prob is not None else "",
        "fair_prob_source": row.get("fair_prob_source", ""),
        "implied_prob_devigged": row.get("implied_prob_devigged", ""),
        "external_event_name": row.get("external_event_name", ""),
        "external_outcome": row.get("external_outcome", ""),
        "bookmaker": row.get("bookmaker", ""),
        "overround": row.get("overround", row.get("bookmaker_overround", "")),
        "provider_timestamp": row.get("timestamp", row.get("provider_timestamp", "")),
        "odds_timestamp": row.get("timestamp", row.get("odds_timestamp", "")),
        "buy_net_edge": row.get("buy_net_edge", ""),
        "best_bid": best_bid if best_bid is not None else "",
        "best_ask": best_ask if best_ask is not None else "",
        "spread": spread if spread is not None else "",
        "depth_top": depth if depth is not None else "",
        "no_action_tracking_only": bool(no_action),
    }
    base.update(paper_preview_details(row, best_bid=best_bid, best_ask=best_ask, spread=spread, depth=depth, no_action=no_action, config=config, stale_reasons=[]))
    return base


def fair_probability(row: dict[str, Any]) -> float | None:
    for key in ("fair_prob", "external_fair_prob", "implied_prob_devigged"):
        value = _float_or_none(row.get(key))
        if value is not None:
            return value
    return None


def paper_preview(
    row: dict[str, Any],
    *,
    best_bid: float | None,
    best_ask: float | None,
    spread: float | None,
    depth: float | None,
    no_action: bool,
    stale: bool,
) -> tuple[str, str]:
    reason = "STALE_ORDERBOOK" if stale else ""
    details = paper_preview_details(row, best_bid=best_bid, best_ask=best_ask, spread=spread, depth=depth, no_action=no_action, config=None, stale_reasons=[reason] if reason else [])
    return str(details["paper_preview_action"]), str(details["paper_preview_reason"])


def paper_preview_details(
    row: dict[str, Any],
    *,
    best_bid: float | None,
    best_ask: float | None,
    spread: float | None,
    depth: float | None,
    no_action: bool,
    config: EffectiveConfig | None,
    stale_reasons: list[str] | None = None,
) -> dict[str, Any]:
    stale_reasons = [reason for reason in (stale_reasons or []) if reason and reason != "FRESH"]
    fair_prob = fair_probability(row)
    price = best_ask
    fee = fee_aware_edge(fair_prob=fair_prob, executable_buy_price=price, config=config)
    action = "WOULD_NOT_TRADE"
    reason = ""
    if stale_reasons:
        reason = stale_reasons[0]
    elif _unsupported_subtype_reason(row):
        reason = _unsupported_subtype_reason(row)
    elif no_action or _truthy(row.get("candidate_sell")):
        reason = "SELL_CANDIDATE_BLOCKED"
    elif lifecycle_mode_for(row, fair_prob=fair_prob) == "BOOK_HEALTH_ONLY":
        reason = "BOOK_HEALTH_ONLY"
    elif fair_prob is None:
        reason = "MISSING_FAIR_PROB"
    elif best_bid is None or best_ask is None:
        reason = "NO_BID_ASK"
    elif _requires_review(config) and (str(row.get("review_status") or "") != "APPROVED" or str(row.get("paper_action_approval") or "") != "APPROVED_OPEN_BUY"):
        reason = "NOT_REVIEW_APPROVED"
    elif _requires_review(config) and not _truthy(row.get("eligible_for_paper")):
        reason = "NOT_ELIGIBLE_FOR_PAPER"
    elif spread is not None and config is not None and config.max_spread is not None and spread > float(config.max_spread):
        reason = "SPREAD_TOO_WIDE"
    elif spread is not None and config is None and spread > 0.10:
        reason = "SPREAD_TOO_WIDE"
    elif (depth or 0.0) <= 0:
        reason = "ZERO_DEPTH"
    else:
        threshold_edge = _float_or_none(fee.get("net_edge_after_fee"))
        if threshold_edge is None:
            threshold_edge = _float_or_none(row.get("buy_net_edge"))
        if threshold_edge is None or threshold_edge < _min_net_edge_after_fee(config):
            reason = "NET_EDGE_TOO_SMALL_AFTER_FEE"
        else:
            action = "WOULD_OPEN_BUY"
            reason = "WOULD_OPEN_BUY"
    lifecycle_mode = lifecycle_mode_for(row, fair_prob=fair_prob)
    notional = min(float(getattr(config, "max_notional_per_trade", DEFAULT_PREVIEW_NOTIONAL) or DEFAULT_PREVIEW_NOTIONAL), DEFAULT_PREVIEW_NOTIONAL) if action == "WOULD_OPEN_BUY" else 0.0
    return {
        "paper_preview_action": action,
        "paper_preview_reason": reason,
        "paper_preview_notional": notional,
        "lifecycle_mode": lifecycle_mode,
        "fair_prob": fair_prob if fair_prob is not None else "",
        **fee,
    }


def lifecycle_mode_for(row: dict[str, Any], *, fair_prob: float | None) -> str:
    if _truthy(row.get("eligible_for_paper")):
        return "PAPER_ELIGIBLE_PREVIEW"
    if fair_prob is not None:
        return "FAIR_VALUE_TRACKING"
    return "BOOK_HEALTH_ONLY"


def fee_aware_edge(*, fair_prob: float | None, executable_buy_price: float | None, config: EffectiveConfig | None) -> dict[str, Any]:
    fee_rate = _fee_rate(config)
    slippage = _paper_slippage(config)
    gross = fair_prob - executable_buy_price if fair_prob is not None and executable_buy_price is not None else None
    estimated_fee = fee_rate * executable_buy_price * (1.0 - executable_buy_price) if executable_buy_price is not None else None
    net = gross - (estimated_fee or 0.0) - slippage if gross is not None else None
    return {
        "fair_prob": fair_prob if fair_prob is not None else "",
        "executable_buy_price": executable_buy_price if executable_buy_price is not None else "",
        "gross_edge": gross if gross is not None else "",
        "estimated_fee_per_share": estimated_fee if estimated_fee is not None else "",
        "slippage_buffer_used": slippage,
        "net_edge_after_fee": net if net is not None else "",
        "net_edge_after_fee_bps": (net * 10000.0) if net is not None else "",
        "fee_rate_used": fee_rate,
        "fee_model_used": "sports_taker_fee_rate" if _paper_use_taker_fee(config) else "maker_fee_rate",
        "min_net_edge_after_fee": _min_net_edge_after_fee(config),
    }


def enrich_preview_with_staleness(rows: list[dict[str, Any]], *, stale: bool, config: EffectiveConfig) -> list[dict[str, Any]]:
    output = []
    for row in rows:
        item = dict(row)
        stale_reasons = ["STALE_ORDERBOOK"] if stale else []
        item.update(paper_preview_details(item, best_bid=_float_or_none(item.get("best_bid")), best_ask=_float_or_none(item.get("best_ask")), spread=_float_or_none(item.get("spread")), depth=_float_or_none(item.get("depth_top")), no_action=_truthy(item.get("no_action_tracking_only")), config=config, stale_reasons=stale_reasons))
        output.append(item)
    return output


def _fee_rate(config: EffectiveConfig | None) -> float:
    if config is None:
        return 0.0
    if _paper_use_taker_fee(config):
        return float(getattr(config, "fees_sports_taker_fee_rate", getattr(config, "fee_rate_default", 0.0)) or 0.0)
    return float(getattr(config, "fees_maker_fee_rate", 0.0) or 0.0)


def _paper_use_taker_fee(config: EffectiveConfig | None) -> bool:
    return bool(getattr(config, "paper_preview_use_taker_fee", True)) if config is not None else False


def _requires_review(config: EffectiveConfig | None) -> bool:
    return bool(getattr(config, "paper_preview_require_review_for_would_open_buy", False)) if config is not None else False


def _paper_slippage(config: EffectiveConfig | None) -> float:
    if config is None:
        return 0.0
    return float(getattr(config, "paper_preview_slippage_buffer", getattr(config, "slippage_buffer", 0.0)) or 0.0)


def _min_net_edge_after_fee(config: EffectiveConfig | None) -> float:
    if config is None:
        return 0.01
    return float(getattr(config, "paper_preview_min_net_edge_after_fee", getattr(config, "min_edge_net", 0.01)) or 0.0)


def _unsupported_subtype_reason(row: dict[str, Any]) -> str:
    reason = str(row.get("subtype_rejection_reason") or "").strip()
    if reason:
        return reason
    supported = str(row.get("pm_subtype_supported") or "").strip().lower()
    if supported == "false":
        return str(row.get("pm_unsupported_reason") or "UNSUPPORTED_MARKET_SUBTYPE")
    subtype = str(row.get("pm_market_subtype") or "").strip()
    if subtype and subtype not in {"full_time_team_win", "full_time_draw", "full_time_over_under"}:
        return str(row.get("pm_unsupported_reason") or "UNSUPPORTED_MARKET_SUBTYPE")
    return ""


def _dedupe_limit(rows: list[dict[str, Any]], max_tokens: int) -> list[dict[str, Any]]:
    seen = set()
    out = []
    for row in rows:
        token = str(row.get("token_id") or "")
        if token and token not in seen:
            seen.add(token)
            out.append(row)
        if len(out) >= max(0, int(max_tokens)):
            break
    return out


def _counts(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "")
        counts[value] = counts.get(value, 0) + 1
    return counts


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


__all__ = [
    "select_lifecycle_tokens",
    "paper_preview",
    "paper_preview_details",
    "fee_aware_edge",
    "fair_probability",
    "lifecycle_mode_for",
    "enrich_preview_with_staleness",
]
