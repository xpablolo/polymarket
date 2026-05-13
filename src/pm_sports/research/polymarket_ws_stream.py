"""Read-only Polymarket public market WebSocket observability flow."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy
from pm_sports.clients.polymarket_ws import MockMarketWS, PolymarketMarketWS, apply_event_to_state, book_state_from_initial_snapshot, event_to_dict, parse_market_ws_message, raw_to_dict, state_to_dict
from pm_sports.config import EffectiveConfig
from pm_sports.data.orderbook_store import parse_orderbook
from pm_sports.data.websocket_store import save_websocket_stream_outputs
from pm_sports.research.ws_candidate_lifecycle import build_ws_candidate_lifecycle
from pm_sports.research.ws_token_selection import select_ws_tokens

DEFAULT_MOCK_FIXTURE = Path("data/examples/polymarket_ws_market_mock.jsonl")


def run_polymarket_ws_stream(
    *,
    selection_mode: str,
    token_ids: list[str] | None,
    max_tokens: int,
    duration_seconds: float | None,
    max_messages: int | None,
    mock: bool,
    config: EffectiveConfig,
    data_dir: str | Path | None = None,
    mock_fixture_path: str | Path | None = None,
    ws_client: Any | None = None,
    clob_client: Any | None = None,
    enable_reconciliation: bool | None = None,
    reconciliation_interval_seconds: float | None = None,
    candidate_lifecycle: bool = False,
    fair_value_csv: str | Path | None = None,
    ready_csv: str | Path | None = None,
    include_research_candidates: bool = False,
    min_edge_net: float | None = None,
    max_spread: float | None = None,
    command: str = "polymarket-ws-stream",
) -> dict[str, Any]:
    data_root = Path(data_dir) if data_dir is not None else config.resolved_data_dir()
    selection = select_ws_tokens(selection_mode=selection_mode, token_ids=token_ids or [], max_tokens=max_tokens, config=config, data_dir=data_root)
    selected_tokens = selection["tokens"]
    ids = [str(row.get("token_id") or "") for row in selected_tokens if str(row.get("token_id") or "")]
    if not ids:
        # Safe report with selection rows only.
        paths = save_websocket_stream_outputs(raw_messages=[], events=[], states=[], selected_tokens=[], selection_rows=selection.get("selection_rows") or [], reconciliation_rows=[], lifecycle_rows=[], config=config, data_dir=data_root, command=command, parameters={"selection_mode": selection_mode, "mode_used": selection.get("mode_used"), "max_tokens": max_tokens, "mock": mock}, errors=["NO_TOKENS_SELECTED"], reconnects=0)
        return {"selection": selection, "selected_tokens": [], "raw_messages": [], "events": [], "states": [], "reconciliation_rows": [], "lifecycle_rows": [], "metrics": {"tokens_selected": 0, "messages_received": 0, "messages_processed": 0, "processed_events": 0, "book_states": 0, "reconnects": 0, "errors": 1}, "paths": paths, "errors": ["NO_TOKENS_SELECTED"]}
    effective_duration = float(duration_seconds if duration_seconds is not None else config.websocket_max_duration_seconds_default)
    effective_max_messages = int(max_messages if max_messages is not None else config.websocket_max_messages_default)
    reconciliation_enabled = config.websocket_reconciliation_enabled if enable_reconciliation is None else bool(enable_reconciliation)
    reconciliation_interval = float(reconciliation_interval_seconds if reconciliation_interval_seconds is not None else config.websocket_reconciliation_interval_seconds)

    rest_client = clob_client or build_rest_client(config)
    initial_snapshots = collect_initial_snapshots(ids, selected_tokens, config, client=rest_client, mock=mock)
    states_by_token = {token: book_state_from_initial_snapshot(token, snapshot, status=snapshot.get("initial_snapshot_status", "INITIAL_REST")) for token, snapshot in initial_snapshots.items()}

    client = ws_client or build_ws_client(config, mock=mock, fixture_path=mock_fixture_path)
    raw_messages: list[dict[str, Any]] = []
    processed_events: list[dict[str, Any]] = []
    reconciliation_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    if reconciliation_enabled:
        reconciliation_rows.extend(reconcile_book_states(ids, states_by_token, selected_tokens, config, client=rest_client, mock=mock))
    last_reconciliation = time.monotonic()
    try:
        stream = client.stream(ids, max_messages=effective_max_messages, max_duration_seconds=effective_duration)
        for raw in stream:
            raw_messages.append(raw_to_dict(raw))
            for event in parse_market_ws_message(raw):
                token = event.token_id or (ids[0] if len(ids) == 1 else "")
                if token and not event.token_id:
                    event.token_id = token
                event_dict = event_to_dict(event)
                processed_events.append(event_dict)
                if not token:
                    continue
                if token not in ids:
                    continue
                if token not in states_by_token:
                    states_by_token[token] = book_state_from_initial_snapshot(token, {}, status="WS_ONLY")
                apply_event_to_state(states_by_token[token], event)
            if reconciliation_enabled and time.monotonic() - last_reconciliation >= reconciliation_interval:
                reconciliation_rows.extend(reconcile_book_states(ids, states_by_token, selected_tokens, config, client=rest_client, mock=mock))
                last_reconciliation = time.monotonic()
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    if reconciliation_enabled:
        reconciliation_rows.extend(reconcile_book_states(ids, states_by_token, selected_tokens, config, client=rest_client, mock=mock))

    states = [merge_state_selection(state_to_dict(state), selected_tokens) for state in states_by_token.values()]
    lifecycle_rows = build_ws_candidate_lifecycle(states=states, events=processed_events, config=config, data_dir=data_root, fair_value_csv=fair_value_csv, ready_csv=ready_csv, include_research_candidates=include_research_candidates, min_edge_net=min_edge_net, max_spread=max_spread) if candidate_lifecycle else []
    parameters = {"selection_mode": selection_mode, "mode_used": selection.get("mode_used"), "fallback_used": selection.get("fallback_used"), "selection_source": selection.get("source"), "token_ids": ids, "max_tokens": max_tokens, "duration_seconds": effective_duration, "max_messages": effective_max_messages, "mock": mock, "ws_url": "mock://polymarket-market-ws" if mock else config.websocket_clob_ws_url, "reconciliation_enabled": reconciliation_enabled, "reconciliation_interval_seconds": reconciliation_interval, "candidate_lifecycle": candidate_lifecycle, "user_channel": False, "auth": False}
    reconnects = int(getattr(client, "reconnect_count", 0) or 0)
    errors.extend(list(getattr(client, "errors", []) or []))
    paths = save_websocket_stream_outputs(raw_messages=raw_messages, events=processed_events, states=states, selected_tokens=selected_tokens, selection_rows=selection.get("selection_rows") or selected_tokens, reconciliation_rows=reconciliation_rows, lifecycle_rows=lifecycle_rows, config=config, data_dir=data_root, command=command, parameters=parameters, errors=errors, reconnects=reconnects)
    metrics = {"tokens_selected": len(selected_tokens), "messages_received": len(raw_messages), "messages_processed": len(raw_messages), "processed_events": len(processed_events), "book_states": len(states), "reconciliation_count": len(reconciliation_rows), "lifecycle_rows": len(lifecycle_rows), "reconnects": reconnects, "errors": len(errors)}
    return {"selection": selection, "selected_tokens": selected_tokens, "raw_messages": raw_messages, "events": processed_events, "states": states, "reconciliation_rows": reconciliation_rows, "lifecycle_rows": lifecycle_rows, "metrics": metrics, "paths": paths, "errors": errors}


def build_ws_client(config: EffectiveConfig, *, mock: bool, fixture_path: str | Path | None = None) -> Any:
    if mock:
        return MockMarketWS(load_mock_messages(fixture_path or DEFAULT_MOCK_FIXTURE))
    if not config.websocket_enabled:
        raise ValueError("websocket.enabled is false in config")
    return PolymarketMarketWS(config.websocket_clob_ws_url or config.clob_ws_url, connect_timeout=config.websocket_connect_timeout, message_timeout=config.websocket_message_timeout, max_reconnects=config.websocket_max_reconnects, reconnect_backoff=config.websocket_reconnect_backoff)


def build_rest_client(config: EffectiveConfig) -> CLOBReadOnlyClient:
    return CLOBReadOnlyClient(config.clob_base_url, timeout=config.data_collection_request_timeout_seconds, retry_policy=RetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds))


def collect_initial_snapshots(ids: list[str], selected_tokens: list[dict[str, Any]], config: EffectiveConfig, *, client: Any | None, mock: bool) -> dict[str, dict[str, Any]]:
    snapshots: dict[str, dict[str, Any]] = {}
    if mock:
        for token in ids:
            snapshots[token] = parse_orderbook({"asset_id": token, "bids": [{"price": "0.40", "size": "100"}], "asks": [{"price": "0.42", "size": "120"}], "tick_size": "0.01"}, token_record={"token_id": token, "market_id": "mock_market", "sport": "football", "market_type": "mock"})
            snapshots[token]["initial_snapshot_status"] = "MOCK_INITIAL"
        return snapshots
    clob = client or build_rest_client(config)
    selected_by_token = {str(row.get("token_id") or ""): row for row in selected_tokens}
    for token in ids:
        token_record = selected_by_token.get(token, {})
        try:
            parsed = parse_orderbook(clob.get_order_book(token), token_record=token_record)
            parsed["initial_snapshot_status"] = "INITIAL_REST_OK" if not parsed.get("error") else "INITIAL_REST_ERROR"
        except Exception as exc:
            parsed = parse_orderbook({}, token_record=token_record)
            parsed["error"] = f"{type(exc).__name__}: {exc}"
            parsed["initial_snapshot_status"] = "INITIAL_REST_ERROR"
        snapshots[token] = parsed
    return snapshots


def reconcile_book_states(ids: list[str], states_by_token: dict[str, Any], selected_tokens: list[dict[str, Any]], config: EffectiveConfig, *, client: Any | None, mock: bool) -> list[dict[str, Any]]:
    rows = []
    snapshots = collect_initial_snapshots(ids[: max(0, int(config.websocket_reconciliation_max_tokens))], selected_tokens, config, client=client, mock=mock)
    for token, rest in snapshots.items():
        state = states_by_token.get(token)
        rows.append(reconciliation_row(token, state_to_dict(state) if state is not None else {}, rest))
    return rows


def reconciliation_row(token: str, ws_state: dict[str, Any], rest: dict[str, Any]) -> dict[str, Any]:
    rest_bid = _float_or_none(rest.get("best_bid"))
    rest_ask = _float_or_none(rest.get("best_ask"))
    rest_depth = _float_or_none(rest.get("depth_top"))
    ws_bid = _float_or_none(ws_state.get("best_bid"))
    ws_ask = _float_or_none(ws_state.get("best_ask"))
    ws_depth = _float_or_none(ws_state.get("depth_top"))
    error = str(rest.get("error") or "")
    status = reconciliation_status(rest_bid, rest_ask, ws_bid, ws_ask, error=error)
    return {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "token_id": token, "market_id": rest.get("market_id") or ws_state.get("market_id") or "", "rest_best_bid": rest_bid, "rest_best_ask": rest_ask, "rest_depth_top": rest_depth, "rest_status": rest.get("initial_snapshot_status", "REST"), "ws_best_bid": ws_bid, "ws_best_ask": ws_ask, "ws_depth_top": ws_depth, "best_bid_diff": _diff(ws_bid, rest_bid), "best_ask_diff": _diff(ws_ask, rest_ask), "depth_diff": _diff(ws_depth, rest_depth), "state_matches_rest": status == "MATCH", "reconciliation_status": status, "error": error}


def reconciliation_status(rest_bid: float | None, rest_ask: float | None, ws_bid: float | None, ws_ask: float | None, *, error: str = "") -> str:
    if error:
        return "REST_ERROR"
    rest_has = rest_bid is not None and rest_ask is not None
    ws_has = ws_bid is not None and ws_ask is not None
    rest_any = rest_bid is not None or rest_ask is not None
    ws_any = ws_bid is not None or ws_ask is not None
    if rest_has and ws_has:
        return "MATCH" if abs((rest_bid or 0) - (ws_bid or 0)) <= 1e-9 and abs((rest_ask or 0) - (ws_ask or 0)) <= 1e-9 else "DIFF_BID_ASK"
    if rest_has and not ws_has:
        return "WS_MISSING_REST_HAS_BOOK"
    if ws_has and not rest_has:
        return "REST_MISSING_WS_HAS_BOOK"
    if rest_any or ws_any:
        return "BOTH_ONE_SIDED"
    return "NO_BID_ASK_BOTH"


def load_mock_messages(path: str | Path) -> list[str | dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"mock websocket fixture not found: {source}")
    rows: list[str | dict[str, Any]] = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            rows.append(line)
    return rows


def merge_state_selection(state: dict[str, Any], selected_tokens: list[dict[str, Any]]) -> dict[str, Any]:
    selected = {str(row.get("token_id") or ""): row for row in selected_tokens}.get(str(state.get("token_id") or ""), {})
    state["selection_reason"] = selected.get("selection_reason", "")
    state["question"] = selected.get("question", "")
    state["outcome"] = selected.get("outcome", "")
    state["eligible_for_paper"] = selected.get("eligible_for_paper", "")
    state["stored_buy_net_edge"] = selected.get("buy_net_edge", "")
    state["stored_implied_prob_devigged"] = selected.get("implied_prob_devigged", "")
    return state


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _diff(left: float | None, right: float | None) -> float | None:
    return left - right if left is not None and right is not None else None


__all__ = ["run_polymarket_ws_stream", "build_ws_client", "collect_initial_snapshots", "reconciliation_status", "reconciliation_row", "reconcile_book_states", "load_mock_messages"]
