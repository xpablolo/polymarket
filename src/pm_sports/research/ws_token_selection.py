"""Token selection for public read-only Polymarket market WebSocket observability."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.market_universe import load_latest_market_universe, profile_reports_dir
from pm_sports.data.orderbook_store import load_latest_orderbook_snapshots

READY_LATEST = "football_ready_for_paper_latest.csv"
FAIR_VALUE_LATEST = "processed/external_fair_value/external_fair_value_football_latest.csv"
SUPPORTED_FOOTBALL_MARKET_TYPES = {"match_winner", "draw", "over_under"}


def select_ws_tokens(*, selection_mode: str, token_ids: list[str] | None, max_tokens: int, config: EffectiveConfig, data_dir: str | Path | None = None) -> dict[str, Any]:
    data_root = Path(data_dir) if data_dir is not None else config.resolved_data_dir()
    mode = str(selection_mode or "top_quality_football").strip().lower()
    explicit = [str(token).strip() for token in (token_ids or []) if str(token).strip()]
    if mode == "explicit_tokens":
        rows = [_token_row({"token_id": token}, token, "EXPLICIT_TOKEN", "cli", status="SELECTED") for token in explicit]
        return _result(rows, rows, mode, False, "cli", max_tokens)
    if mode == "executable_football":
        tokens, considered = load_executable_football_tokens(data_root, config)
        return _result(tokens, considered, mode, False, "latest_orderbooks", max_tokens)
    if mode == "ready_for_paper":
        rows = load_ready_for_paper_tokens(data_root)
        if rows:
            return _result(rows, rows, mode, False, READY_LATEST, max_tokens)
        fallback = load_high_confidence_tokens(data_root)
        if fallback:
            return _result(fallback, fallback, "high_confidence_matches", True, str(data_root / FAIR_VALUE_LATEST), max_tokens)
        top = load_top_quality_football_tokens(data_root, config)
        return _result(top, top, "top_quality_football", True, "latest_orderbooks", max_tokens)
    if mode in {"high_confidence_matches", "football_candidates"}:
        rows = load_high_confidence_tokens(data_root, candidates_only=(mode == "football_candidates"))
        if rows:
            return _result(rows, rows, mode, False, str(data_root / FAIR_VALUE_LATEST), max_tokens)
        top = load_top_quality_football_tokens(data_root, config)
        return _result(top, top, "top_quality_football", True, "latest_orderbooks", max_tokens)
    if mode == "top_quality_football":
        rows = load_top_quality_football_tokens(data_root, config)
        return _result(rows, rows, mode, False, "latest_orderbooks", max_tokens)
    raise ValueError(f"unsupported selection_mode: {selection_mode}")


def load_ready_for_paper_tokens(data_dir: str | Path) -> list[dict[str, Any]]:
    reports_dir = profile_reports_dir(data_dir, "football_only")
    path = reports_dir / READY_LATEST
    if not path.exists():
        candidates = sorted(item for item in reports_dir.glob("football_ready_for_paper_*.csv") if item.name != READY_LATEST)
        path = candidates[-1] if candidates else path
    rows = _load_csv(path)
    output = []
    for row in rows:
        if "eligible_for_paper" in row and not _truthy(row.get("eligible_for_paper")):
            continue
        token = str(row.get("token_id") or "").strip()
        if token:
            output.append(_token_row(row, token, "READY_FOR_PAPER", str(path), status="SELECTED"))
    return output


def load_high_confidence_tokens(data_dir: str | Path, *, candidates_only: bool = False) -> list[dict[str, Any]]:
    path = Path(data_dir) / FAIR_VALUE_LATEST
    rows = _load_csv(path)
    output = []
    for row in rows:
        token = str(row.get("token_id") or "").strip()
        if not token:
            continue
        if candidates_only and not (_truthy(row.get("candidate")) or _truthy(row.get("candidate_buy")) or _truthy(row.get("candidate_sell"))):
            continue
        if not candidates_only and not (row.get("match_decision") == "MATCH_HIGH_CONFIDENCE" or str(row.get("match_confidence") or "").lower() == "high"):
            continue
        reason = "FOOTBALL_CANDIDATE" if candidates_only else "HIGH_CONFIDENCE_MATCH"
        output.append(_token_row(row, token, reason, str(path), status="SELECTED"))
    return sorted(output, key=lambda item: abs(_float_or_none(item.get("buy_net_edge")) or 0.0), reverse=True)


def load_top_quality_football_tokens(data_dir: str | Path, config: EffectiveConfig) -> list[dict[str, Any]]:
    books = load_latest_orderbook_snapshots(data_dir, universe_profile="football_only")
    markets = load_latest_market_universe(data_dir, universe_profile="football_only")
    markets_by_id = {str(m.get("market_id") or ""): m for m in markets}
    rows = []
    for book in books:
        token = str(book.get("token_id") or "").strip()
        if not token:
            continue
        best_bid = _float_or_none(book.get("best_bid"))
        best_ask = _float_or_none(book.get("best_ask"))
        spread = _float_or_none(book.get("spread"))
        depth = _float_or_none(book.get("depth_top")) or 0.0
        if best_bid is None or best_ask is None:
            continue
        if config.max_spread is not None and spread is not None and spread > config.max_spread:
            continue
        market = markets_by_id.get(str(book.get("market_id") or ""), {})
        row = dict(book)
        row.setdefault("question", market.get("question", ""))
        row.setdefault("outcome", book.get("outcome", ""))
        row["mid"] = _mid(best_bid, best_ask)
        row["selection_score"] = depth - ((spread or 0.0) * 1000.0)
        rows.append(_token_row(row, token, "TOP_QUALITY_FOOTBALL_ORDERBOOK", "latest_orderbooks", status="SELECTED"))
    return sorted(rows, key=lambda item: _float_or_none(item.get("executable_score")) or 0.0, reverse=True)


def load_executable_football_tokens(data_dir: str | Path, config: EffectiveConfig) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    markets = load_latest_market_universe(data_dir, universe_profile="football_only")
    books = load_latest_orderbook_snapshots(data_dir, universe_profile="football_only")
    book_by_token = {str(book.get("token_id") or ""): book for book in books if str(book.get("token_id") or "")}
    selected: list[dict[str, Any]] = []
    considered: list[dict[str, Any]] = []
    for market in markets:
        market_type = str(market.get("market_type") or "")
        token_ids = _coerce_list(market.get("clobTokenIds"))
        outcomes = _coerce_list(market.get("outcomes"))
        if str(market.get("sport") or "") != "football":
            continue
        for idx, token in enumerate(token_ids):
            row = {"market_id": str(market.get("market_id") or ""), "question": str(market.get("question") or ""), "outcome": str(outcomes[idx]) if idx < len(outcomes) else "", "market_type": market_type}
            book = book_by_token.get(token, {})
            row.update(book)
            status_reason = executable_rejection_reason(market, token, book, config)
            if status_reason == "SELECTED":
                enriched = _token_row(row, token, "SELECTED", "latest_orderbooks", status="SELECTED")
                selected.append(enriched)
                considered.append(enriched)
            else:
                considered.append(_token_row(row, token, status_reason, "latest_orderbooks", status="REJECTED"))
    selected = sorted(selected, key=lambda item: _float_or_none(item.get("executable_score")) or 0.0, reverse=True)
    return selected, considered


def executable_rejection_reason(market: dict[str, Any], token: str, book: dict[str, Any], config: EffectiveConfig) -> str:
    if str(market.get("market_type") or "") not in SUPPORTED_FOOTBALL_MARKET_TYPES:
        return "UNSUPPORTED_MARKET_TYPE"
    if not token:
        return "INVALID_TOKEN"
    if _truthy(market.get("closed")):
        return "CLOSED_MARKET"
    if not _truthy(market.get("enable_order_book")):
        return "NO_BID_ASK"
    best_bid = _float_or_none(book.get("best_bid"))
    best_ask = _float_or_none(book.get("best_ask"))
    if best_bid is None or best_ask is None or best_ask <= best_bid:
        return "NO_BID_ASK"
    mid = _mid(best_bid, best_ask)
    if best_bid >= 0.98 or best_ask <= 0.02 or mid < 0.05 or mid > 0.95:
        return "EXTREME_PRICE"
    spread = _float_or_none(book.get("spread"))
    if spread is None:
        spread = best_ask - best_bid
    if config.max_spread is not None and spread > config.max_spread:
        return "SPREAD_TOO_WIDE"
    if (_float_or_none(book.get("depth_top")) or 0.0) <= 0:
        return "ZERO_DEPTH"
    return "SELECTED"


def _result(tokens: list[dict[str, Any]], considered_rows: list[dict[str, Any]], mode: str, fallback_used: bool, source: str, max_tokens: int) -> dict[str, Any]:
    limited = _dedupe_limit(tokens, max_tokens)
    limited_ids = {row.get("token_id") for row in limited}
    normalized_considered = []
    for row in considered_rows:
        item = dict(row)
        if item.get("token_id") in limited_ids and item.get("selection_status") != "REJECTED":
            item["selection_status"] = "SELECTED"
        elif item.get("selection_status") == "SELECTED" and item.get("token_id") not in limited_ids:
            item["selection_status"] = "REJECTED"
            item["selection_reason"] = "MAX_TOKENS_LIMIT"
        normalized_considered.append(item)
    return {"tokens": limited, "selection_rows": normalized_considered or limited, "mode_used": mode, "fallback_used": fallback_used, "source": source}


def _token_row(row: dict[str, Any], token: str, reason: str, source: str, *, status: str) -> dict[str, Any]:
    best_bid = _float_or_none(row.get("best_bid"))
    best_ask = _float_or_none(row.get("best_ask"))
    spread = _float_or_none(row.get("spread"))
    if spread is None and best_bid is not None and best_ask is not None:
        spread = best_ask - best_bid
    mid = _float_or_none(row.get("mid"))
    if mid is None and best_bid is not None and best_ask is not None:
        mid = _mid(best_bid, best_ask)
    depth = _float_or_none(row.get("depth_top")) or 0.0
    executable_score = depth - ((spread or 0.0) * 1000.0) - (abs((mid or 0.5) - 0.5) * 100.0)
    return {"token_id": token, "market_id": str(row.get("market_id") or ""), "question": str(row.get("question") or ""), "outcome": str(row.get("outcome") or ""), "selection_status": status, "selection_reason": reason, "selection_source": source, "best_bid": best_bid if best_bid is not None else "", "best_ask": best_ask if best_ask is not None else "", "mid": mid if mid is not None else "", "spread": spread if spread is not None else "", "depth_top": depth if depth else row.get("depth_top", ""), "executable_score": executable_score, "market_type": str(row.get("market_type") or ""), "implied_prob_devigged": row.get("implied_prob_devigged", ""), "buy_net_edge": row.get("buy_net_edge", ""), "eligible_for_paper": row.get("eligible_for_paper", ""), "match_decision": row.get("match_decision", "")}


def _dedupe_limit(rows: list[dict[str, Any]], max_tokens: int) -> list[dict[str, Any]]:
    seen = set()
    output = []
    for row in rows:
        token = str(row.get("token_id") or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        output.append(row)
        if len(output) >= max(0, int(max_tokens)):
            break
    return output


def _load_csv(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        return []
    with source.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _coerce_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                return [str(item) for item in parsed] if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                return []
        return [text] if text else []
    return []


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


def _mid(best_bid: float, best_ask: float) -> float:
    return (best_bid + best_ask) / 2


__all__ = ["select_ws_tokens", "load_ready_for_paper_tokens", "load_high_confidence_tokens", "load_top_quality_football_tokens", "load_executable_football_tokens", "executable_rejection_reason"]
