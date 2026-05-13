"""Read-only Polymarket Data API client for smart-wallet research.

Only public GET endpoints are used. There is no auth, signing, wallet handling,
private-key support, order posting, cancellation, or execution integration here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pm_sports.research.smart_wallets.schemas import (
    MarketPosition,
    WalletTrade,
    market_position_from_raw,
    wallet_trade_from_raw,
)


DATA_API_BASE_URL = "https://data-api.polymarket.com"


class SmartWalletDataError(RuntimeError):
    """Raised when a public Data API request fails.

    The attached fields are intentionally small and safe for report metadata:
    no full response payloads, no auth context, and only the public GET params.
    """

    def __init__(
        self,
        message: str,
        *,
        endpoint: str | None = None,
        status_code: int | None = None,
        response_body_truncated: str = "",
        params: dict[str, Any] | None = None,
        offset: int | None = None,
        limit: int | None = None,
    ) -> None:
        self.message = message
        self.endpoint = endpoint
        self.status_code = status_code
        self.response_body_truncated = _truncate_text(response_body_truncated, max_chars=500)
        self.params = dict(params or {})
        self.offset = offset
        self.limit = limit
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        details: list[str] = []
        if self.endpoint:
            details.append(f"endpoint={self.endpoint}")
        if self.status_code is not None:
            details.append(f"status_code={self.status_code}")
        if self.offset is not None:
            details.append(f"offset={self.offset}")
        if self.limit is not None:
            details.append(f"limit={self.limit}")
        if self.params:
            details.append(f"params={_short_json(self.params)}")
        if self.response_body_truncated:
            details.append(f"response_body_truncated={self.response_body_truncated!r}")
        if not details:
            return self.message
        return f"{self.message} ({'; '.join(details)})"

    def to_metadata(self) -> dict[str, Any]:
        """Return bounded, JSON-safe diagnostics for report metadata."""
        return {
            "endpoint": self.endpoint,
            "status_code": self.status_code,
            "response_body_truncated": self.response_body_truncated,
            "params": dict(self.params),
            "offset": self.offset,
            "limit": self.limit,
            "message": str(self),
        }


@dataclass(frozen=True, slots=True)
class SmartWalletDataClient:
    base_url: str = DATA_API_BASE_URL
    timeout: float = 20.0
    user_agent: str = "pm-sports-research/0.1"
    last_market_positions_diagnostics: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)
    last_trades_diagnostics: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def get_market_positions(
        self,
        condition_id: str,
        status: str = "ALL",
        sort_by: str = "TOTAL_PNL",
        sort_direction: str = "DESC",
        limit: int = 100,
        offset: int = 0,
    ) -> list[MarketPosition]:
        payload = self.get_market_positions_payload(
            condition_id,
            status=status,
            sort_by=sort_by,
            sort_direction=sort_direction,
            limit=limit,
            offset=offset,
        )
        rows, normalize_diagnostics = _normalize_market_positions_response(payload)
        positions, parse_diagnostics = _parse_market_position_rows(rows)
        diagnostics = _merge_position_diagnostics(normalize_diagnostics, parse_diagnostics)
        object.__setattr__(self, "last_market_positions_diagnostics", diagnostics)
        return positions

    def get_market_positions_payload(
        self,
        condition_id: str,
        status: str = "ALL",
        sort_by: str = "TOTAL_PNL",
        sort_direction: str = "DESC",
        limit: int = 100,
        offset: int = 0,
    ) -> Any:
        """Return the raw public Data API market-positions payload."""
        return self._get_json(
            "/v1/market-positions",
            params={
                "market": condition_id,
                "status": status,
                "sortBy": sort_by,
                "sortDirection": sort_direction,
                "limit": _positive_limit(limit),
                "offset": max(0, int(offset)),
            },
        )

    def get_trades(
        self,
        condition_id: str | None = None,
        proxy_wallet: str | None = None,
        side: str | None = None,
        taker_only: bool = True,
        limit: int = 1000,
        offset: int = 0,
    ) -> list[WalletTrade]:
        payload = self.get_trades_payload(
            condition_id=condition_id,
            proxy_wallet=proxy_wallet,
            side=side,
            taker_only=taker_only,
            limit=limit,
            offset=offset,
        )
        rows = _extract_list(payload, keys=("data", "trades", "results"))
        trades, diagnostics = _parse_trade_rows(rows)
        object.__setattr__(self, "last_trades_diagnostics", diagnostics)
        return trades

    def get_trades_payload(
        self,
        condition_id: str | None = None,
        proxy_wallet: str | None = None,
        side: str | None = None,
        taker_only: bool = True,
        limit: int = 1000,
        offset: int = 0,
    ) -> Any:
        """Return the raw public Data API trades payload."""
        return self._get_json(
            "/trades",
            params={
                "market": condition_id,
                "user": proxy_wallet,
                "limit": _positive_limit(limit),
                "offset": max(0, int(offset)),
                "takerOnly": str(bool(taker_only)).lower(),
                "side": side.upper() if side else None,
            },
        )

    def get_leaderboard(
        self,
        category: str = "SPORTS",
        time_period: str = "MONTH",
        order_by: str = "PNL",
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        payload = self._get_json(
            "/v1/leaderboard",
            params={
                "category": category,
                "timePeriod": time_period,
                "orderBy": order_by,
                "limit": _positive_limit(limit),
                "offset": max(0, int(offset)),
            },
        )
        return _as_dict_list(payload, keys=("data", "leaderboard", "results"))

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        clean = _clean_params(params or {})
        query = f"?{urlencode(clean, doseq=True)}" if clean else ""
        url = f"{self.base_url.rstrip('/')}{path}{query}"
        request = Request(url, headers={"User-Agent": self.user_agent}, method="GET")
        try:
            with urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - public read-only Data API endpoint
                status = int(getattr(response, "status", 200) or 200)
                body = response.read().decode("utf-8")
        except HTTPError as exc:
            response_body = _read_error_body(exc)
            reason = getattr(exc, "reason", getattr(exc, "msg", ""))
            raise SmartWalletDataError(
                f"Polymarket Data API GET {path} failed with HTTP {exc.code}: {reason}",
                endpoint=path,
                status_code=int(exc.code),
                response_body_truncated=response_body,
                params=clean,
                offset=_int_param(clean.get("offset")),
                limit=_int_param(clean.get("limit")),
            ) from exc
        except (URLError, TimeoutError) as exc:
            raise SmartWalletDataError(
                f"Polymarket Data API GET {path} failed: {exc}",
                endpoint=path,
                params=clean,
                offset=_int_param(clean.get("offset")),
                limit=_int_param(clean.get("limit")),
            ) from exc
        if status < 200 or status >= 300:
            raise SmartWalletDataError(
                f"Polymarket Data API GET {path} failed with HTTP {status}",
                endpoint=path,
                status_code=status,
                response_body_truncated=body,
                params=clean,
                offset=_int_param(clean.get("offset")),
                limit=_int_param(clean.get("limit")),
            )
        if not body.strip():
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise SmartWalletDataError(
                f"Polymarket Data API GET {path} returned invalid JSON",
                endpoint=path,
                status_code=status,
                response_body_truncated=body,
                params=clean,
                offset=_int_param(clean.get("offset")),
                limit=_int_param(clean.get("limit")),
            ) from exc


def _clean_params(params: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in params.items() if value is not None and value != ""}


def _positive_limit(limit: int) -> int:
    return max(1, int(limit))


def _int_param(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _read_error_body(exc: HTTPError) -> str:
    try:
        raw = exc.read()
    except Exception:  # pragma: no cover - defensive around urllib error wrappers
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw or "")


def _truncate_text(value: str, *, max_chars: int = 500) -> str:
    text = str(value or "")
    return text if len(text) <= max_chars else text[:max_chars]


def _short_json(value: Any, *, max_chars: int = 500) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        text = str(value)
    return _truncate_text(text, max_chars=max_chars)


def _as_dict_list(payload: Any, *, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _normalize_market_positions_response(raw: Any) -> tuple[list[Any], dict[str, Any]]:
    """Normalize public market-position payloads into flat row dicts.

    The Data API can return either a flat row list or token blocks shaped like
    ``[{token, positions: [...]}]``. Keep this defensive and non-throwing so a
    diagnostic run cannot die on one malformed row.
    """
    diagnostics: dict[str, Any] = {
        "raw_position_blocks_count": 0,
        "normalized_position_rows_count": 0,
        "parsed_positions_count": 0,
        "position_parse_errors_count": 0,
        "first_position_parse_error_sample": "",
    }
    if isinstance(raw, dict):
        if isinstance(raw.get("data"), list):
            rows, nested_diagnostics = _normalize_market_positions_response(raw["data"])
            nested_diagnostics["response_wrapper_key"] = "data"
            return rows, nested_diagnostics
        if isinstance(raw.get("positions"), list):
            rows = _flatten_position_blocks(raw["positions"])
            diagnostics["raw_position_blocks_count"] = len(raw["positions"])
            diagnostics["normalized_position_rows_count"] = len(rows)
            diagnostics["response_wrapper_key"] = "positions"
            return rows, diagnostics
        diagnostics["unexpected_market_positions_shape"] = type(raw).__name__
        diagnostics["top_level_keys"] = list(raw.keys())
        return [], diagnostics
    if isinstance(raw, list):
        rows = _flatten_position_blocks(raw)
        diagnostics["raw_position_blocks_count"] = len(raw)
        diagnostics["normalized_position_rows_count"] = len(rows)
        return rows, diagnostics
    diagnostics["unexpected_market_positions_shape"] = type(raw).__name__
    return [], diagnostics


def _flatten_position_blocks(blocks: list[Any]) -> list[Any]:
    rows: list[Any] = []
    for block in blocks:
        if isinstance(block, dict) and isinstance(block.get("positions"), list):
            parent_token = _first_present(block, "token", "token_id", "tokenId", "asset", "asset_id", "assetId")
            for nested in block["positions"]:
                if isinstance(nested, dict):
                    row = dict(nested)
                    if parent_token is not None and not _has_any_key(row, ("token", "token_id", "tokenId")):
                        row["token"] = parent_token
                    rows.append(row)
                else:
                    rows.append(nested)
            continue
        rows.append(block)
    return rows


def _parse_market_position_rows(rows: list[Any]) -> tuple[list[MarketPosition], dict[str, Any]]:
    """Parse normalized market-position rows with diagnostics and no raises."""
    diagnostics: dict[str, Any] = {
        "raw_position_blocks_count": 0,
        "normalized_position_rows_count": len(rows),
        "parsed_positions_count": 0,
        "position_parse_errors_count": 0,
        "first_position_parse_error_sample": "",
    }
    positions: list[MarketPosition] = []
    for row in rows:
        if not isinstance(row, dict):
            _record_parse_error(diagnostics, "position_parse_errors_count", "first_position_parse_error_sample", "non-dict row", row)
            continue
        try:
            position = market_position_from_raw(row)
        except Exception as exc:  # noqa: BLE001 - malformed public rows should be diagnostics, not fatal
            _record_parse_error(diagnostics, "position_parse_errors_count", "first_position_parse_error_sample", f"{type(exc).__name__}: {exc}", row)
            continue
        if not position.proxy_wallet or not (position.asset or position.token or position.condition_id):
            _record_parse_error(diagnostics, "position_parse_errors_count", "first_position_parse_error_sample", "missing required position identity fields", row)
            continue
        positions.append(position)
    diagnostics["parsed_positions_count"] = len(positions)
    return positions, diagnostics


def _merge_position_diagnostics(normalize_diagnostics: dict[str, Any], parse_diagnostics: dict[str, Any]) -> dict[str, Any]:
    diagnostics = dict(normalize_diagnostics)
    diagnostics["normalized_position_rows_count"] = parse_diagnostics.get("normalized_position_rows_count", diagnostics.get("normalized_position_rows_count", 0))
    diagnostics["parsed_positions_count"] = parse_diagnostics.get("parsed_positions_count", 0)
    diagnostics["position_parse_errors_count"] = parse_diagnostics.get("position_parse_errors_count", 0)
    diagnostics["first_position_parse_error_sample"] = parse_diagnostics.get("first_position_parse_error_sample", "")
    return diagnostics


def _parse_trade_rows(rows: list[Any]) -> tuple[list[WalletTrade], dict[str, Any]]:
    diagnostics: dict[str, Any] = {
        "raw_trades_count": len(rows),
        "parsed_trades_count": 0,
        "trade_parse_errors_count": 0,
        "first_trade_parse_error_sample": "",
    }
    trades: list[WalletTrade] = []
    for row in rows:
        if not isinstance(row, dict):
            _record_parse_error(diagnostics, "trade_parse_errors_count", "first_trade_parse_error_sample", "non-dict row", row)
            continue
        try:
            trade = wallet_trade_from_raw(row)
        except Exception as exc:  # noqa: BLE001 - malformed public rows should be diagnostics, not fatal
            _record_parse_error(diagnostics, "trade_parse_errors_count", "first_trade_parse_error_sample", f"{type(exc).__name__}: {exc}", row)
            continue
        if not trade.proxy_wallet or not (trade.asset or trade.condition_id or trade.transaction_hash):
            _record_parse_error(diagnostics, "trade_parse_errors_count", "first_trade_parse_error_sample", "missing required trade identity fields", row)
            continue
        trades.append(trade)
    diagnostics["parsed_trades_count"] = len(trades)
    return trades, diagnostics


def _extract_list(payload: Any, *, keys: tuple[str, ...]) -> list[Any]:
    if isinstance(payload, list):
        return list(payload)
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return list(value)
        nested = payload.get("payload")
        if isinstance(nested, dict):
            for key in keys:
                value = nested.get(key)
                if isinstance(value, list):
                    return list(value)
    return []


def _record_parse_error(
    diagnostics: dict[str, Any],
    count_key: str,
    sample_key: str,
    reason: str,
    row: Any,
) -> None:
    diagnostics[count_key] = int(diagnostics.get(count_key, 0)) + 1
    if not diagnostics.get(sample_key):
        diagnostics[sample_key] = _truncate_sample({"reason": reason, "row": row})


def _truncate_sample(value: Any, *, max_chars: int = 500) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        text = str(value)
    return text if len(text) <= max_chars else f"{text[:max_chars]}...<truncated>"


def _first_present(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None


def _has_any_key(raw: dict[str, Any], keys: tuple[str, ...]) -> bool:
    return any(key in raw and raw[key] not in (None, "") for key in keys)
