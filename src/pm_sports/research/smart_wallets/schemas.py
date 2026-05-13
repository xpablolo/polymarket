"""Schemas and safe parsers for public Polymarket smart-wallet research data.

This module is intentionally research-only: it models public Data API responses
and contains no authentication, signing, order, cancellation, or execution logic.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class MarketPosition:
    token: str = ""
    proxy_wallet: str = ""
    name: str = ""
    verified: bool = False
    asset: str = ""
    condition_id: str = ""
    avg_price: float | None = None
    size: float = 0.0
    curr_price: float | None = None
    current_value: float = 0.0
    cash_pnl: float = 0.0
    total_bought: float = 0.0
    realized_pnl: float = 0.0
    total_pnl: float = 0.0
    outcome: str = ""
    outcome_index: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WalletTrade:
    proxy_wallet: str = ""
    side: str = ""
    asset: str = ""
    condition_id: str = ""
    size: float = 0.0
    price: float = 0.0
    timestamp: str = ""
    title: str = ""
    slug: str = ""
    event_slug: str = ""
    outcome: str = ""
    outcome_index: int | None = None
    name: str = ""
    pseudonym: str = ""
    transaction_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WalletProfile:
    proxy_wallet: str = ""
    condition_id: str = ""
    n_trades: int = 0
    buy_trades: int = 0
    sell_trades: int = 0
    total_buy_size: float = 0.0
    total_sell_size: float = 0.0
    gross_volume: float = 0.0
    avg_trade_size: float = 0.0
    vwap_buy: float | None = None
    vwap_sell: float | None = None
    first_trade_ts: str = ""
    last_trade_ts: str = ""
    realized_pnl: float = 0.0
    total_pnl: float = 0.0
    cash_pnl: float = 0.0
    current_size: float = 0.0
    current_value: float = 0.0
    outcome: str = ""
    concentration_warning: str = ""
    sample_warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PriceSnapshot:
    asset_id: str = ""
    token_id: str = ""
    condition_id: str = ""
    timestamp: str = ""
    best_bid: float | None = None
    best_ask: float | None = None
    mid: float | None = None
    spread: float | None = None
    source: str = ""
    raw_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TradeMarkout:
    proxy_wallet: str = ""
    condition_id: str = ""
    asset: str = ""
    side: str = ""
    outcome: str = ""
    outcome_index: int | None = None
    trade_timestamp: str = ""
    trade_price: float = 0.0
    trade_size: float = 0.0
    horizon_seconds: int = 0
    target_timestamp: str = ""
    matched_snapshot_timestamp: str = ""
    future_mid: float | None = None
    future_best_bid: float | None = None
    future_best_ask: float | None = None
    future_spread: float | None = None
    signed_markout: float | None = None
    signed_markout_bps_or_pp: float | None = None
    notional_markout: float | None = None
    match_status: str = ""
    match_latency_seconds: float | None = None
    source: str = ""
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WalletMarkoutSummary:
    proxy_wallet: str = ""
    condition_id: str = ""
    n_trades: int = 0
    n_marked_trades: int = 0
    n_missing_markouts: int = 0
    gross_volume: float = 0.0
    avg_signed_markout_60s: float | None = None
    avg_signed_markout_300s: float | None = None
    avg_signed_markout_900s: float | None = None
    avg_signed_markout_3600s: float | None = None
    median_signed_markout_300s: float | None = None
    hit_rate_300s: float | None = None
    volume_weighted_markout_300s: float | None = None
    notional_markout_300s: float | None = None
    markout_score: float = 0.0
    warnings: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_market_positions_response(payload: Any) -> list[MarketPosition]:
    """Parse a Data API market-positions payload without raising on bad rows."""
    positions: list[MarketPosition] = []
    for row in _market_position_rows(payload):
        if not isinstance(row, dict):
            continue
        position = market_position_from_raw(row)
        if not position.proxy_wallet or not (position.asset or position.token or position.condition_id):
            continue
        positions.append(position)
    return positions


def parse_trades_response(payload: Any) -> list[WalletTrade]:
    """Parse a Data API trades payload without raising on bad rows."""
    trades: list[WalletTrade] = []
    for row in _as_list(payload, keys=("data", "trades", "results")):
        if not isinstance(row, dict):
            continue
        trades.append(wallet_trade_from_raw(row))
    return trades


def market_position_from_raw(raw: dict[str, Any]) -> MarketPosition:
    return MarketPosition(
        token=_as_str(_first(raw, "token", "token_id", "tokenId", "asset", "asset_id", "assetId")),
        proxy_wallet=_as_str(_first(raw, "proxy_wallet", "proxyWallet", "proxyWalletAddress", "user", "address", "wallet")),
        name=_as_str(_first(raw, "name", "displayName", "username")),
        verified=_as_bool(_first(raw, "verified", "isVerified")),
        asset=_as_str(_first(raw, "asset", "asset_id", "assetId", "token", "token_id", "tokenId")),
        condition_id=_as_str(_first(raw, "condition_id", "conditionId", "market", "marketId")),
        avg_price=_as_optional_float(_first(raw, "avg_price", "avgPrice", "averagePrice")),
        size=_as_float(_first(raw, "size", "shares", "quantity")),
        curr_price=_as_optional_float(_first(raw, "curr_price", "currPrice", "currentPrice", "price")),
        current_value=_as_float(_first(raw, "current_value", "currentValue", "value")),
        cash_pnl=_as_float(_first(raw, "cash_pnl", "cashPnl", "cashPnL")),
        total_bought=_as_float(_first(raw, "total_bought", "totalBought", "bought")),
        realized_pnl=_as_float(_first(raw, "realized_pnl", "realizedPnl", "realizedPnL")),
        total_pnl=_as_float(_first(raw, "total_pnl", "totalPnl", "totalPnL", "pnl")),
        outcome=_as_str(_first(raw, "outcome", "outcomeName", "sideOutcome")),
        outcome_index=_as_optional_int(_first(raw, "outcome_index", "outcomeIndex", "outcome_idx")),
    )


def wallet_trade_from_raw(raw: dict[str, Any]) -> WalletTrade:
    return WalletTrade(
        proxy_wallet=_as_str(_first(raw, "proxy_wallet", "proxyWallet", "proxyWalletAddress", "user", "address", "wallet")),
        side=_as_str(_first(raw, "side", "tradeSide")).upper(),
        asset=_as_str(_first(raw, "asset", "asset_id", "assetId", "token", "token_id", "tokenId")),
        condition_id=_as_str(_first(raw, "condition_id", "conditionId", "market", "marketId")),
        size=_as_float(_first(raw, "size", "shares", "quantity")),
        price=_as_float(_first(raw, "price", "tradePrice")),
        timestamp=_as_str(_first(raw, "timestamp", "createdAt", "created_at", "time")),
        title=_as_str(_first(raw, "title", "question", "marketTitle")),
        slug=_as_str(_first(raw, "slug", "marketSlug")),
        event_slug=_as_str(_first(raw, "event_slug", "eventSlug")),
        outcome=_as_str(_first(raw, "outcome", "outcomeName")),
        outcome_index=_as_optional_int(_first(raw, "outcome_index", "outcomeIndex", "outcome_idx")),
        name=_as_str(_first(raw, "name", "displayName", "username")),
        pseudonym=_as_str(_first(raw, "pseudonym", "pseudo", "profileName")),
        transaction_hash=_as_str(_first(raw, "transaction_hash", "transactionHash", "txHash", "hash")),
    )


def _as_list(payload: Any, *, keys: tuple[str, ...]) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
        nested = payload.get("payload")
        if isinstance(nested, dict):
            for key in keys:
                value = nested.get(key)
                if isinstance(value, list):
                    return value
    return []


def _market_position_rows(payload: Any) -> list[Any]:
    """Return flat market-position rows across known public Data API shapes."""
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            return _market_position_rows(payload["data"])
        if isinstance(payload.get("positions"), list):
            return _flatten_position_blocks(payload["positions"])
        nested = payload.get("payload")
        if isinstance(nested, dict):
            return _market_position_rows(nested)
        return _as_list(payload, keys=("marketPositions", "results"))
    if isinstance(payload, list):
        return _flatten_position_blocks(payload)
    return []


def _flatten_position_blocks(rows_or_blocks: list[Any]) -> list[Any]:
    rows: list[Any] = []
    for item in rows_or_blocks:
        if isinstance(item, dict) and isinstance(item.get("positions"), list):
            parent_token = _first(item, "token", "token_id", "tokenId", "asset", "asset_id", "assetId")
            for nested in item["positions"]:
                if isinstance(nested, dict):
                    row = dict(nested)
                    if parent_token is not None and not _has_any_key(row, ("token", "token_id", "tokenId")):
                        row["token"] = parent_token
                    rows.append(row)
                else:
                    rows.append(nested)
            continue
        rows.append(item)
    return rows


def _first(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None


def _has_any_key(raw: dict[str, Any], keys: tuple[str, ...]) -> bool:
    return any(key in raw and raw[key] not in (None, "") for key in keys)


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _as_float(value: Any) -> float:
    parsed = _as_optional_float(value)
    return 0.0 if parsed is None else parsed


def _as_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in {"1", "true", "t", "yes", "y", "verified"}
