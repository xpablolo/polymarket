"""Public read-only Polymarket CLOB market WebSocket client and parsers.

Only the public market channel is supported. There are deliberately no auth
headers, no signing hooks, no user channel, and no order/trading surfaces here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator
from urllib.parse import urlparse

from pm_sports.data.schemas import BookState, WebSocketOrderBookEvent, WebSocketRawMessage

MARKET_CHANNEL = "market"
FORBIDDEN_CHANNELS = {"user", "auth", "orders"}


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PolymarketWebSocketError(RuntimeError):
    """Raised for public market WebSocket failures."""


class PolymarketMarketWS:
    """Minimal dependency-free public CLOB market WebSocket client."""

    def __init__(self, url: str, *, connect_timeout: float = 10.0, message_timeout: float = 10.0, max_reconnects: int = 2, reconnect_backoff: float = 1.0) -> None:
        self.url = str(url)
        self.connect_timeout = float(connect_timeout)
        self.message_timeout = float(message_timeout)
        self.max_reconnects = int(max_reconnects)
        self.reconnect_backoff = float(reconnect_backoff)
        self.reconnect_count = 0
        self.errors: list[str] = []

    @staticmethod
    def subscription_payload(token_ids: list[str], *, custom_feature_enabled: bool = True) -> dict[str, Any]:
        clean = [str(token).strip() for token in token_ids if str(token).strip()]
        return {"assets_ids": clean, "type": MARKET_CHANNEL, "custom_feature_enabled": custom_feature_enabled}

    def stream(self, token_ids: list[str], *, max_messages: int, max_duration_seconds: float) -> Iterator[WebSocketRawMessage]:
        if any(str(token).strip().lower() in FORBIDDEN_CHANNELS for token in token_ids):
            raise PolymarketWebSocketError("forbidden token/channel value for public market websocket")
        deadline = time.monotonic() + max(0.0, float(max_duration_seconds))
        received = 0
        attempts = 0
        while attempts <= self.max_reconnects and received < max_messages and time.monotonic() < deadline:
            sock: socket.socket | None = None
            try:
                sock = self._connect()
                self._send_json(sock, self.subscription_payload(token_ids))
                while received < max_messages and time.monotonic() < deadline:
                    remaining = max(0.1, min(self.message_timeout, deadline - time.monotonic()))
                    sock.settimeout(remaining)
                    text = self._recv_text(sock)
                    if text is None:
                        continue
                    received += 1
                    yield raw_message_from_text(text, url=self.url, token_ids=token_ids)
            except (TimeoutError, socket.timeout):
                break
            except Exception as exc:
                self.errors.append(f"{type(exc).__name__}: {exc}")
                attempts += 1
                self.reconnect_count += 1 if attempts <= self.max_reconnects else 0
                if attempts > self.max_reconnects or time.monotonic() >= deadline:
                    break
                time.sleep(self.reconnect_backoff * attempts)
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def _connect(self) -> socket.socket:
        parsed = urlparse(self.url)
        if parsed.scheme not in {"wss", "ws"}:
            raise PolymarketWebSocketError(f"unsupported websocket scheme: {parsed.scheme}")
        host = parsed.hostname
        if not host:
            raise PolymarketWebSocketError("websocket host is required")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        raw_sock = socket.create_connection((host, port), timeout=self.connect_timeout)
        sock: socket.socket = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=host) if parsed.scheme == "wss" else raw_sock
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = "\r\n".join([
            f"GET {path} HTTP/1.1",
            f"Host: {host}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
            "User-Agent: pm-sports-research/0.1",
            "",
            "",
        ])
        sock.sendall(request.encode("ascii"))
        response = self._recv_http_response(sock)
        if " 101 " not in response.split("\r\n", 1)[0]:
            raise PolymarketWebSocketError(f"websocket handshake failed: {response.splitlines()[0] if response else 'empty response'}")
        expected = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode("ascii")
        if expected not in response:
            raise PolymarketWebSocketError("websocket handshake accept key mismatch")
        return sock

    def _recv_http_response(self, sock: socket.socket) -> str:
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\r\n\r\n" in b"".join(chunks):
                break
        return b"".join(chunks).decode("latin1", errors="replace")

    def _send_json(self, sock: socket.socket, payload: dict[str, Any]) -> None:
        self._send_text(sock, json.dumps(payload, separators=(",", ":")))

    def _send_text(self, sock: socket.socket, text: str) -> None:
        payload = text.encode("utf-8")
        frame = bytearray([0x81])
        length = len(payload)
        mask_key = os.urandom(4)
        if length < 126:
            frame.append(0x80 | length)
        elif length <= 65535:
            frame.append(0x80 | 126)
            frame.extend(struct.pack("!H", length))
        else:
            frame.append(0x80 | 127)
            frame.extend(struct.pack("!Q", length))
        frame.extend(mask_key)
        frame.extend(bytes(payload[index] ^ mask_key[index % 4] for index in range(length)))
        sock.sendall(bytes(frame))

    def _recv_text(self, sock: socket.socket) -> str | None:
        first = _recv_exact(sock, 2)
        opcode = first[0] & 0x0F
        masked = bool(first[1] & 0x80)
        length = first[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", _recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
        mask = _recv_exact(sock, 4) if masked else b""
        payload = _recv_exact(sock, length) if length else b""
        if masked and mask:
            payload = bytes(payload[index] ^ mask[index % 4] for index in range(len(payload)))
        if opcode == 0x8:
            raise PolymarketWebSocketError("websocket closed by server")
        if opcode == 0x9:
            self._send_pong(sock, payload)
            return None
        if opcode == 0xA or opcode != 0x1:
            return None
        return payload.decode("utf-8", errors="replace")

    def _send_pong(self, sock: socket.socket, payload: bytes) -> None:
        frame = bytearray([0x8A])
        mask_key = os.urandom(4)
        frame.append(0x80 | len(payload))
        frame.extend(mask_key)
        frame.extend(bytes(payload[index] ^ mask_key[index % 4] for index in range(len(payload))))
        sock.sendall(bytes(frame))


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise PolymarketWebSocketError("websocket connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def raw_message_from_text(text: str, *, url: str, token_ids: list[str]) -> WebSocketRawMessage:
    try:
        payload = json.loads(text)
        status = "parsed_json"
        error = ""
    except json.JSONDecodeError as exc:
        payload = None
        status = "parse_error"
        error = f"JSONDecodeError: {exc}"
    return WebSocketRawMessage(received_at=utc_iso(), url=url, channel=MARKET_CHANNEL, subscription_token_ids=list(token_ids), raw_text=text, raw_json=payload, parse_status=status, error=error)


def parse_market_ws_message(raw: WebSocketRawMessage | dict[str, Any] | str) -> list[WebSocketOrderBookEvent]:
    if isinstance(raw, WebSocketRawMessage):
        received_at = raw.received_at
        payload = raw.raw_json
        raw_payload = raw.raw_json if raw.raw_json is not None else raw.raw_text
        if raw.parse_status == "parse_error":
            return [WebSocketOrderBookEvent(received_at=received_at, event_type="parse_error", parse_status="parse_error", raw_json=raw_payload)]
    elif isinstance(raw, str):
        return parse_market_ws_message(raw_message_from_text(raw, url="", token_ids=[]))
    else:
        received_at = str(raw.get("received_at") or utc_iso())
        payload = raw
    payloads = payload if isinstance(payload, list) else [payload]
    events: list[WebSocketOrderBookEvent] = []
    for item in payloads:
        if not isinstance(item, dict):
            events.append(WebSocketOrderBookEvent(received_at=received_at, event_type="unknown", parse_status="unknown_message_type", raw_json=item))
            continue
        event_type = str(item.get("event_type") or item.get("type") or item.get("eventType") or "unknown").strip().lower()
        if event_type in {"book", "orderbook", "snapshot"}:
            events.append(_parse_book_event(item, received_at=received_at))
        elif event_type in {"price_change", "pricechange", "price_changes"}:
            events.extend(_parse_price_change(item, received_at=received_at))
        elif event_type in {"best_bid_ask", "bestbidask", "best_bidask"}:
            events.append(_parse_best_bid_ask(item, received_at=received_at))
        elif event_type in {"trade", "last_trade_price", "last_trade"}:
            events.append(_parse_trade_event(item, received_at=received_at, event_type=event_type))
        elif event_type in {"tick_size_change", "tick_size"}:
            events.append(_parse_tick_event(item, received_at=received_at))
        elif event_type in {"market_resolved", "resolved"}:
            events.append(WebSocketOrderBookEvent(received_at=received_at, event_type="market_resolved", token_id=_token_id(item), market_id=_market_id(item), parse_status="parsed", raw_json=item))
        elif event_type in {"new_market", "market", "market_event"}:
            events.append(WebSocketOrderBookEvent(received_at=received_at, event_type="new_market" if event_type == "new_market" else "market_event", token_id=_token_id(item), market_id=_market_id(item), parse_status="parsed", raw_json=item))
        else:
            events.append(WebSocketOrderBookEvent(received_at=received_at, event_type=event_type or "unknown", token_id=_token_id(item), market_id=_market_id(item), parse_status="unknown_message_type", raw_json=item))
    return events


def _parse_book_event(item: dict[str, Any], *, received_at: str) -> WebSocketOrderBookEvent:
    bids = _parse_levels(item.get("bids") or item.get("buys") or item.get("buy") or [])
    asks = _parse_levels(item.get("asks") or item.get("sells") or item.get("sell") or [])
    best_bid, bid_size = _best_bid(bids)
    best_ask, ask_size = _best_ask(asks)
    return _event_with_book_metrics(WebSocketOrderBookEvent(received_at=received_at, event_type="book", token_id=_token_id(item), market_id=_market_id(item), best_bid=best_bid, best_ask=best_ask, bid_size=bid_size, ask_size=ask_size, tick_size=_float_or_none(item.get("tick_size") or item.get("tickSize")), bids=bids, asks=asks, parse_status="parsed", raw_json=item))


def _parse_price_change(item: dict[str, Any], *, received_at: str) -> list[WebSocketOrderBookEvent]:
    changes = item.get("price_changes") or item.get("priceChanges") or item.get("changes")
    if not isinstance(changes, list):
        changes = [item]
    events: list[WebSocketOrderBookEvent] = []
    for change in changes:
        if not isinstance(change, dict):
            continue
        side = str(change.get("side") or change.get("hash") or "").upper()
        size = _float_or_none(change.get("size") or change.get("s"))
        best_bid = _float_or_none(change.get("best_bid") or change.get("bestBid"))
        best_ask = _float_or_none(change.get("best_ask") or change.get("bestAsk"))
        bid_size = _float_or_none(change.get("bid_size") or change.get("bidSize"))
        ask_size = _float_or_none(change.get("ask_size") or change.get("askSize"))
        event = WebSocketOrderBookEvent(
            received_at=received_at,
            event_type="price_change",
            token_id=_token_id(change) or _token_id(item),
            market_id=_market_id(change) or _market_id(item),
            side=side,
            price=_float_or_none(change.get("price") or change.get("p")),
            size=size,
            best_bid=best_bid,
            best_ask=best_ask,
            bid_size=bid_size,
            ask_size=ask_size,
            level_removed=(size == 0.0),
            removal_reason="SIZE_ZERO" if size == 0.0 else "",
            parse_status="parsed",
            raw_json=item,
        )
        events.append(_event_with_book_metrics(event))
    return events or [WebSocketOrderBookEvent(received_at=received_at, event_type="price_change", token_id=_token_id(item), market_id=_market_id(item), parse_status="insufficient_event", raw_json=item)]


def _parse_best_bid_ask(item: dict[str, Any], *, received_at: str) -> WebSocketOrderBookEvent:
    return _event_with_book_metrics(WebSocketOrderBookEvent(received_at=received_at, event_type="best_bid_ask", token_id=_token_id(item), market_id=_market_id(item), best_bid=_float_or_none(item.get("best_bid") or item.get("bestBid") or item.get("bid")), best_ask=_float_or_none(item.get("best_ask") or item.get("bestAsk") or item.get("ask")), bid_size=_float_or_none(item.get("bid_size") or item.get("bidSize")), ask_size=_float_or_none(item.get("ask_size") or item.get("askSize")), parse_status="parsed", raw_json=item))


def _parse_trade_event(item: dict[str, Any], *, received_at: str, event_type: str) -> WebSocketOrderBookEvent:
    return WebSocketOrderBookEvent(received_at=received_at, event_type="trade" if event_type == "trade" else "last_trade_price", token_id=_token_id(item), market_id=_market_id(item), trade_price=_float_or_none(item.get("price") or item.get("last_trade_price") or item.get("lastTradePrice")), trade_size=_float_or_none(item.get("size") or item.get("amount")), trade_side=str(item.get("side") or ""), parse_status="parsed", raw_json=item)


def _parse_tick_event(item: dict[str, Any], *, received_at: str) -> WebSocketOrderBookEvent:
    return WebSocketOrderBookEvent(received_at=received_at, event_type="tick_size_change", token_id=_token_id(item), market_id=_market_id(item), tick_size=_float_or_none(item.get("tick_size") or item.get("new_tick_size") or item.get("tickSize")), parse_status="parsed", raw_json=item)


def apply_event_to_state(state: BookState, event: WebSocketOrderBookEvent) -> BookState:
    if not state.first_seen_at:
        state.first_seen_at = event.received_at
    state.last_updated_at = event.received_at
    state.last_event_type = event.event_type
    state.update_count += 1
    if event.market_id:
        state.market_id = event.market_id
    if event.event_type == "book":
        state.snapshot_count += 1
        # Book events are full snapshots when bids/asks are present. Empty sides
        # mean the provider supplied no visible level; do not fabricate one.
        state.best_bid = event.best_bid
        state.best_ask = event.best_ask
        state.bid_size = event.bid_size
        state.ask_size = event.ask_size
        state.depth_top = event.depth_top or 0.0
        state.tick_size = event.tick_size if event.tick_size is not None else state.tick_size
    elif event.event_type == "best_bid_ask":
        state.best_bid_ask_count += 1
        _apply_best_bid_ask(state, event)
    elif event.event_type == "price_change":
        state.price_change_count += 1
        if event.level_removed:
            state.removed_level_count += 1
        _apply_price_change(state, event)
    elif event.event_type in {"trade", "last_trade_price"}:
        state.trade_count += 1
        if event.trade_price is not None:
            state.last_trade_price = event.trade_price
        if event.trade_size is not None:
            state.last_trade_size = event.trade_size
    elif event.event_type == "tick_size_change" and event.tick_size is not None:
        state.tick_size = event.tick_size
    elif event.event_type == "market_resolved":
        state.status = "MARKET_RESOLVED"
    elif event.parse_status == "unknown_message_type":
        state.unknown_count += 1
    _refresh_book_state_metrics(state)
    return state


def book_state_from_initial_snapshot(token_id: str, snapshot: dict[str, Any] | None, *, status: str = "INITIAL_REST") -> BookState:
    snapshot = snapshot or {}
    best_bid = _float_or_none(snapshot.get("best_bid"))
    best_ask = _float_or_none(snapshot.get("best_ask"))
    depth_top = _float_or_none(snapshot.get("depth_top"))
    state = BookState(token_id=str(token_id), market_id=str(snapshot.get("market_id") or snapshot.get("market") or ""), best_bid=best_bid, best_ask=best_ask, bid_size=_float_or_none(snapshot.get("bid_size")), ask_size=_float_or_none(snapshot.get("ask_size")), depth_top=depth_top or 0.0, tick_size=_float_or_none(snapshot.get("tick_size")), first_seen_at=utc_iso(), last_updated_at=utc_iso(), initial_best_bid=best_bid, initial_best_ask=best_ask, initial_depth_top=depth_top, initial_rest_best_bid=best_bid, initial_rest_best_ask=best_ask, initial_rest_depth_top=depth_top, initial_snapshot_status=status, status=status, error=str(snapshot.get("error") or ""))
    return _refresh_book_state_metrics(state)


def event_to_dict(event: WebSocketOrderBookEvent) -> dict[str, Any]:
    return asdict(event)


def state_to_dict(state: BookState) -> dict[str, Any]:
    return asdict(state)


def raw_to_dict(raw: WebSocketRawMessage) -> dict[str, Any]:
    return asdict(raw)


def _apply_best_bid_ask(state: BookState, event: WebSocketOrderBookEvent) -> None:
    if event.best_bid is not None:
        state.best_bid = event.best_bid
    if event.best_ask is not None:
        state.best_ask = event.best_ask
    if event.bid_size is not None:
        state.bid_size = event.bid_size
    if event.ask_size is not None:
        state.ask_size = event.ask_size


def _apply_price_change(state: BookState, event: WebSocketOrderBookEvent) -> None:
    if event.best_bid is not None or event.best_ask is not None:
        _apply_best_bid_ask(state, event)
        return
    if event.price is None:
        return
    side = str(event.side or "").upper()
    size = event.size or 0.0
    if side in {"BUY", "BID", "BIDS"}:
        if size <= 0 and state.best_bid == event.price:
            state.best_bid = None
            state.bid_size = None
        elif size > 0 and (state.best_bid is None or event.price >= state.best_bid):
            state.best_bid = event.price
            state.bid_size = size
    elif side in {"SELL", "ASK", "ASKS"}:
        if size <= 0 and state.best_ask == event.price:
            state.best_ask = None
            state.ask_size = None
        elif size > 0 and (state.best_ask is None or event.price <= state.best_ask):
            state.best_ask = event.price
            state.ask_size = size


def _refresh_book_state_metrics(state: BookState) -> BookState:
    state.mid = (state.best_bid + state.best_ask) / 2 if state.best_bid is not None and state.best_ask is not None else None
    state.spread = state.best_ask - state.best_bid if state.best_bid is not None and state.best_ask is not None else None
    if state.bid_size is not None or state.ask_size is not None:
        state.depth_top = (state.bid_size or 0.0) + (state.ask_size or 0.0)
    state.drift_best_bid = state.best_bid - state.initial_best_bid if state.best_bid is not None and state.initial_best_bid is not None else None
    state.drift_best_ask = state.best_ask - state.initial_best_ask if state.best_ask is not None and state.initial_best_ask is not None else None
    if state.error:
        state.status = "ERROR"
    elif state.status == "MARKET_RESOLVED":
        pass
    elif state.best_bid is not None and state.best_ask is not None:
        state.status = "OK"
    else:
        state.status = "NO_BID_ASK"
    return state


def _event_with_book_metrics(event: WebSocketOrderBookEvent) -> WebSocketOrderBookEvent:
    event.mid = (event.best_bid + event.best_ask) / 2 if event.best_bid is not None and event.best_ask is not None else None
    event.spread = event.best_ask - event.best_bid if event.best_bid is not None and event.best_ask is not None else None
    event.depth_top = (event.bid_size or 0.0) + (event.ask_size or 0.0)
    return event


def _parse_levels(value: Any) -> list[dict[str, float]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    levels: list[dict[str, float]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        price = _float_or_none(item.get("price") or item.get("p"))
        size = _float_or_none(item.get("size") or item.get("s"))
        if price is not None and size is not None:
            levels.append({"price": price, "size": size})
    return levels


def _best_bid(levels: list[dict[str, float]]) -> tuple[float | None, float | None]:
    if not levels:
        return None, None
    best = max(levels, key=lambda item: item["price"])
    return best["price"], best["size"]


def _best_ask(levels: list[dict[str, float]]) -> tuple[float | None, float | None]:
    if not levels:
        return None, None
    best = min(levels, key=lambda item: item["price"])
    return best["price"], best["size"]


def _token_id(item: dict[str, Any]) -> str:
    return str(item.get("asset_id") or item.get("assetId") or item.get("token_id") or item.get("tokenId") or item.get("asset_id_left") or "")


def _market_id(item: dict[str, Any]) -> str:
    return str(item.get("market") or item.get("market_id") or item.get("marketId") or "")


def _float_or_none(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


CLOBMarketWS = PolymarketMarketWS


class MockMarketWS:
    def __init__(self, messages: Iterable[str | dict[str, Any]]) -> None:
        self.messages = list(messages)
        self.reconnect_count = 0
        self.errors: list[str] = []

    def stream(self, token_ids: list[str] | None = None, *, max_messages: int = 500, max_duration_seconds: float = 300) -> Iterator[WebSocketRawMessage]:
        for item in self.messages[: max(0, int(max_messages))]:
            text = json.dumps(item) if isinstance(item, dict) else str(item)
            yield raw_message_from_text(text, url="mock://polymarket-market-ws", token_ids=token_ids or [])


__all__ = [
    "BookState",
    "CLOBMarketWS",
    "MARKET_CHANNEL",
    "MockMarketWS",
    "PolymarketMarketWS",
    "PolymarketWebSocketError",
    "WebSocketOrderBookEvent",
    "WebSocketRawMessage",
    "apply_event_to_state",
    "book_state_from_initial_snapshot",
    "event_to_dict",
    "parse_market_ws_message",
    "raw_message_from_text",
    "raw_to_dict",
    "state_to_dict",
]
