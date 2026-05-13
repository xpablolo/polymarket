"""Project configuration loading with a single YAML source of truth.

`config/config.yaml` is the canonical project configuration. A small, explicit
set of environment variables may override only the operational settings that
were already supported by the previous `load_settings()` facade.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping


_ENV_OVERRIDES = {
    "PM_SPORTS_DATA_DIR": ("app", "data_dir"),
    "PM_SPORTS_GAMMA_BASE_URL": ("polymarket", "gamma_base_url"),
    "PM_SPORTS_CLOB_BASE_URL": ("polymarket", "clob_base_url"),
    "PM_SPORTS_CLOB_WS_URL": ("polymarket", "clob_ws_url"),
}


@dataclass(frozen=True)
class EffectiveConfig:
    """Flattened, typed runtime config used by backtests and paper runs."""

    data_dir: Path = Path("./data")
    gamma_base_url: str = "https://gamma-api.polymarket.com"
    clob_base_url: str = "https://clob.polymarket.com"
    clob_ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    websocket_enabled: bool = True
    websocket_clob_ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    websocket_connect_timeout: float = 10.0
    websocket_message_timeout: float = 10.0
    websocket_max_reconnects: int = 2
    websocket_reconnect_backoff: float = 1.0
    websocket_heartbeat_interval: float = 30.0
    websocket_raw_logging_enabled: bool = True
    websocket_processed_logging_enabled: bool = True
    websocket_max_messages_default: int = 500
    websocket_max_duration_seconds_default: int = 300
    websocket_reconciliation_enabled: bool = True
    websocket_reconciliation_interval_seconds: float = 30.0
    websocket_reconciliation_max_tokens: int = 20
    paper_mode: bool = True
    live_trading_enabled: bool = False
    strict_backtest: bool = True
    initial_cash: float = 1_000.0
    min_edge_net: float = 0.01
    max_spread: float | None = 0.10
    min_liquidity: float = 0.0
    fee_rate_default: float = 0.0
    slippage_buffer: float = 0.0
    delay_seconds: float = 0.0
    fees_default_taker_fee_rate: float = 0.0
    fees_sports_taker_fee_rate: float = 0.03
    fees_maker_fee_rate: float = 0.0
    paper_preview_use_taker_fee: bool = True
    paper_preview_slippage_buffer: float = 0.0
    paper_preview_min_net_edge_after_fee: float = 0.02
    paper_preview_require_review_for_would_open_buy: bool = False
    lifecycle_max_odds_age_seconds: int = 300
    lifecycle_max_provider_collect_age_seconds: int = 300
    lifecycle_max_book_age_seconds: int = 90
    lifecycle_max_ws_state_age_seconds: int = 90
    lifecycle_max_reconciliation_age_seconds: int = 90
    lifecycle_max_fair_value_age_seconds: int = 300
    lifecycle_max_ready_csv_age_seconds: int = 600
    max_notional_per_trade: float = 250.0
    max_position_per_market: float = 1_000.0
    max_total_exposure: float = 1_000.0
    allow_shorting: bool = False
    allow_partial_fills: bool = True
    data_collection_market_limit: int = 500
    data_collection_universe_profile: str = "sports_all"
    data_collection_sports_only: bool = True
    data_collection_football_only: bool = False
    data_collection_min_liquidity: float = 0.0
    data_collection_min_volume_24h: float = 0.0
    data_collection_require_enable_order_book: bool = True
    data_collection_request_timeout_seconds: float = 20.0
    data_collection_max_retries: int = 3
    data_collection_retry_backoff_seconds: float = 1.0
    data_collection_clob_snapshot_limit: int = 200
    data_collection_polling_interval_seconds: float = 5.0
    odds_provider_default_bookmaker_selection_mode: str = "priority"
    odds_provider_bookmaker_priority: list[str] = field(default_factory=lambda: ["pinnacle", "williamhill", "betonlineag", "coolbet", "casumo", "mybookieag"])
    odds_provider_max_bookmakers_per_event: int = 5
    odds_provider_max_overround: float = 0.08
    odds_provider_football_sport_keys: list[str] = field(default_factory=lambda: ["soccer_epl", "soccer_spain_la_liga", "soccer_germany_bundesliga", "soccer_italy_serie_a", "soccer_france_ligue_one", "soccer_uefa_champs_league", "soccer_uefa_europa_league", "soccer_usa_mls"])
    odds_provider_multi_league_markets: str = "h2h,totals"
    odds_provider_multi_league_regions: str = "uk,eu"
    odds_provider_multi_league_odds_format: str = "decimal"
    odds_provider_multi_league_bookmaker_selection_mode: str = "priority"
    matching_max_time_diff_minutes_reliable: int = 180
    matching_max_time_diff_minutes_enddate_fallback: int = 1440
    matching_allow_enddate_fallback_if_name_strong: bool = True
    matching_require_orderbook_for_provider_matching: bool = True
    config_path: Path | None = None
    env_overrides: dict[str, str] = field(default_factory=dict)

    @property
    def config_hash(self) -> str:
        """Stable hash of the effective config that affects a run."""
        return config_hash(self.to_dict(include_hash=False))

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "data_dir": _stable_path(self.data_dir),
            "gamma_base_url": self.gamma_base_url,
            "clob_base_url": self.clob_base_url,
            "clob_ws_url": self.clob_ws_url,
            "websocket": {
                "enabled": self.websocket_enabled,
                "clob_ws_url": self.websocket_clob_ws_url,
                "connect_timeout": self.websocket_connect_timeout,
                "message_timeout": self.websocket_message_timeout,
                "max_reconnects": self.websocket_max_reconnects,
                "reconnect_backoff": self.websocket_reconnect_backoff,
                "heartbeat_interval": self.websocket_heartbeat_interval,
                "raw_logging_enabled": self.websocket_raw_logging_enabled,
                "processed_logging_enabled": self.websocket_processed_logging_enabled,
                "max_messages_default": self.websocket_max_messages_default,
                "max_duration_seconds_default": self.websocket_max_duration_seconds_default,
                "reconciliation_enabled": self.websocket_reconciliation_enabled,
                "reconciliation_interval_seconds": self.websocket_reconciliation_interval_seconds,
                "reconciliation_max_tokens": self.websocket_reconciliation_max_tokens,
            },
            "paper_mode": self.paper_mode,
            "live_trading_enabled": self.live_trading_enabled,
            "strict_backtest": self.strict_backtest,
            "initial_cash": self.initial_cash,
            "min_edge_net": self.min_edge_net,
            "max_spread": self.max_spread,
            "min_liquidity": self.min_liquidity,
            "fee_rate_default": self.fee_rate_default,
            "slippage_buffer": self.slippage_buffer,
            "delay_seconds": self.delay_seconds,
            "fees": {
                "default_taker_fee_rate": self.fees_default_taker_fee_rate,
                "sports_taker_fee_rate": self.fees_sports_taker_fee_rate,
                "maker_fee_rate": self.fees_maker_fee_rate,
            },
            "paper_preview": {
                "use_taker_fee": self.paper_preview_use_taker_fee,
                "slippage_buffer": self.paper_preview_slippage_buffer,
                "min_net_edge_after_fee": self.paper_preview_min_net_edge_after_fee,
                "require_review_for_would_open_buy": self.paper_preview_require_review_for_would_open_buy,
            },
            "lifecycle": {
                "max_odds_age_seconds": self.lifecycle_max_odds_age_seconds,
                "max_provider_collect_age_seconds": self.lifecycle_max_provider_collect_age_seconds,
                "max_book_age_seconds": self.lifecycle_max_book_age_seconds,
                "max_ws_state_age_seconds": self.lifecycle_max_ws_state_age_seconds,
                "max_reconciliation_age_seconds": self.lifecycle_max_reconciliation_age_seconds,
                "max_fair_value_age_seconds": self.lifecycle_max_fair_value_age_seconds,
                "max_ready_csv_age_seconds": self.lifecycle_max_ready_csv_age_seconds,
            },
            "max_notional_per_trade": self.max_notional_per_trade,
            "max_position_per_market": self.max_position_per_market,
            "max_total_exposure": self.max_total_exposure,
            "allow_shorting": self.allow_shorting,
            "allow_partial_fills": self.allow_partial_fills,
            "data_collection": {
                "market_limit": self.data_collection_market_limit,
                "universe_profile": self.data_collection_universe_profile,
                "sports_only": self.data_collection_sports_only,
                "football_only": self.data_collection_football_only,
                "min_liquidity": self.data_collection_min_liquidity,
                "min_volume_24h": self.data_collection_min_volume_24h,
                "require_enable_order_book": self.data_collection_require_enable_order_book,
                "request_timeout_seconds": self.data_collection_request_timeout_seconds,
                "max_retries": self.data_collection_max_retries,
                "retry_backoff_seconds": self.data_collection_retry_backoff_seconds,
                "clob_snapshot_limit": self.data_collection_clob_snapshot_limit,
                "polling_interval_seconds": self.data_collection_polling_interval_seconds,
            },
            "env_overrides": dict(sorted(self.env_overrides.items())),
            "odds_provider": {
                "default_bookmaker_selection_mode": self.odds_provider_default_bookmaker_selection_mode,
                "bookmaker_priority": list(self.odds_provider_bookmaker_priority),
                "max_bookmakers_per_event": self.odds_provider_max_bookmakers_per_event,
                "max_overround": self.odds_provider_max_overround,
                "football_sport_keys": list(self.odds_provider_football_sport_keys),
                "multi_league_markets": self.odds_provider_multi_league_markets,
                "multi_league_regions": self.odds_provider_multi_league_regions,
                "multi_league_odds_format": self.odds_provider_multi_league_odds_format,
                "multi_league_bookmaker_selection_mode": self.odds_provider_multi_league_bookmaker_selection_mode,
            },
            "matching": {
                "max_time_diff_minutes_reliable": self.matching_max_time_diff_minutes_reliable,
                "max_time_diff_minutes_enddate_fallback": self.matching_max_time_diff_minutes_enddate_fallback,
                "allow_enddate_fallback_if_name_strong": self.matching_allow_enddate_fallback_if_name_strong,
                "require_orderbook_for_provider_matching": self.matching_require_orderbook_for_provider_matching,
            },
        }
        if include_hash:
            payload["config_hash"] = self.config_hash
        return payload

    def resolved_data_dir(self, project_root: Path | None = None) -> Path:
        if self.data_dir.is_absolute():
            return self.data_dir
        return (project_root or Path.cwd()) / self.data_dir


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("./data")
    gamma_base_url: str = "https://gamma-api.polymarket.com"
    clob_base_url: str = "https://clob.polymarket.com"
    clob_ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    paper_only: bool = True
    effective_config: EffectiveConfig | None = None


def load_effective_config(project_root: Path | None = None, config_path: Path | None = None) -> EffectiveConfig:
    """Load the effective runtime config.

    `config/config.yaml` is the canonical source. Environment overrides are
    intentionally limited to the variables that existed before this loader, so
    research parameters like `initial_cash` or `max_spread` cannot be silently
    overridden by ad-hoc env vars.
    """
    root = _resolve_project_root(project_root, config_path)
    path = config_path or root / "config" / "config.yaml"
    data = _read_yaml_mapping(path)
    applied_env: dict[str, str] = {}
    for env_name, keys in _ENV_OVERRIDES.items():
        value = os.getenv(env_name)
        if value is None:
            continue
        _set_nested(data, keys, value)
        applied_env[env_name] = value

    app = _section(data, "app")
    polymarket = _section(data, "polymarket")
    strategy = _section(data, "strategy")
    execution = _section(data, "execution")
    risk = _section(data, "risk")
    safety = _section(data, "safety")
    data_collection = _section(data, "data_collection")
    odds_provider = _section(data, "odds_provider")
    matching = _section(data, "matching")
    websocket = _section(data, "websocket")
    fees = _section(data, "fees")
    paper_preview = _section(data, "paper_preview")
    lifecycle = _section(data, "lifecycle")

    cfg = EffectiveConfig(
        data_dir=Path(_get(app, "data_dir", "./data")),
        gamma_base_url=str(_get(polymarket, "gamma_base_url", EffectiveConfig.gamma_base_url)),
        clob_base_url=str(_get(polymarket, "clob_base_url", EffectiveConfig.clob_base_url)),
        clob_ws_url=str(_get(polymarket, "clob_ws_url", EffectiveConfig.clob_ws_url)),
        websocket_enabled=bool(_get(websocket, "enabled", True)),
        websocket_clob_ws_url=str(_get(websocket, "clob_ws_url", _get(polymarket, "clob_ws_url", EffectiveConfig.clob_ws_url))),
        websocket_connect_timeout=float(_get(websocket, "connect_timeout", 10.0)),
        websocket_message_timeout=float(_get(websocket, "message_timeout", 10.0)),
        websocket_max_reconnects=int(_get(websocket, "max_reconnects", 2)),
        websocket_reconnect_backoff=float(_get(websocket, "reconnect_backoff", 1.0)),
        websocket_heartbeat_interval=float(_get(websocket, "heartbeat_interval", 30.0)),
        websocket_raw_logging_enabled=bool(_get(websocket, "raw_logging_enabled", True)),
        websocket_processed_logging_enabled=bool(_get(websocket, "processed_logging_enabled", True)),
        websocket_max_messages_default=int(_get(websocket, "max_messages_default", 500)),
        websocket_max_duration_seconds_default=int(_get(websocket, "max_duration_seconds_default", 300)),
        websocket_reconciliation_enabled=bool(_get(websocket, "reconciliation_enabled", True)),
        websocket_reconciliation_interval_seconds=float(_get(websocket, "reconciliation_interval_seconds", 30.0)),
        websocket_reconciliation_max_tokens=int(_get(websocket, "reconciliation_max_tokens", 20)),
        paper_mode=bool(_get(app, "paper_mode", _get(app, "paper_only", True))),
        live_trading_enabled=bool(_get(safety, "live_trading_enabled", _get(safety, "real_trading_enabled", False))),
        strict_backtest=bool(_get(execution, "strict_backtest", True)),
        initial_cash=float(_get(execution, "initial_cash", 1_000.0)),
        min_edge_net=float(_get(strategy, "min_edge_net", 0.01)),
        max_spread=_optional_float(_get(strategy, "max_spread", 0.10)),
        min_liquidity=float(_get(strategy, "min_liquidity", 0.0)),
        fee_rate_default=float(_get(execution, "fee_rate_default", 0.0)),
        slippage_buffer=float(_get(execution, "slippage_buffer", 0.0)),
        delay_seconds=float(_get(execution, "delay_seconds", 0.0)),
        fees_default_taker_fee_rate=float(_get(fees, "default_taker_fee_rate", 0.0)),
        fees_sports_taker_fee_rate=float(_get(fees, "sports_taker_fee_rate", 0.03)),
        fees_maker_fee_rate=float(_get(fees, "maker_fee_rate", 0.0)),
        paper_preview_use_taker_fee=bool(_get(paper_preview, "use_taker_fee", True)),
        paper_preview_slippage_buffer=float(_get(paper_preview, "slippage_buffer", 0.0)),
        paper_preview_min_net_edge_after_fee=float(_get(paper_preview, "min_net_edge_after_fee", 0.02)),
        paper_preview_require_review_for_would_open_buy=bool(_get(paper_preview, "require_review_for_would_open_buy", False)),
        lifecycle_max_odds_age_seconds=int(_get(lifecycle, "max_odds_age_seconds", 300)),
        lifecycle_max_provider_collect_age_seconds=int(_get(lifecycle, "max_provider_collect_age_seconds", 300)),
        lifecycle_max_book_age_seconds=int(_get(lifecycle, "max_book_age_seconds", 90)),
        lifecycle_max_ws_state_age_seconds=int(_get(lifecycle, "max_ws_state_age_seconds", 90)),
        lifecycle_max_reconciliation_age_seconds=int(_get(lifecycle, "max_reconciliation_age_seconds", 90)),
        lifecycle_max_fair_value_age_seconds=int(_get(lifecycle, "max_fair_value_age_seconds", 300)),
        lifecycle_max_ready_csv_age_seconds=int(_get(lifecycle, "max_ready_csv_age_seconds", 600)),
        max_notional_per_trade=float(_get(risk, "max_notional_per_trade", 250.0)),
        max_position_per_market=float(_get(risk, "max_position_per_market", 1_000.0)),
        max_total_exposure=float(_get(risk, "max_total_exposure", 1_000.0)),
        allow_shorting=bool(_get(risk, "allow_shorting", False)),
        allow_partial_fills=bool(_get(execution, "allow_partial_fills", True)),
        data_collection_market_limit=int(_get(data_collection, "market_limit", 500)),
        data_collection_universe_profile=str(_get(data_collection, "universe_profile", "sports_all")),
        data_collection_sports_only=bool(_get(data_collection, "sports_only", True)),
        data_collection_football_only=bool(_get(data_collection, "football_only", False)),
        data_collection_min_liquidity=float(_get(data_collection, "min_liquidity", 0.0)),
        data_collection_min_volume_24h=float(_get(data_collection, "min_volume_24h", 0.0)),
        data_collection_require_enable_order_book=bool(_get(data_collection, "require_enable_order_book", True)),
        data_collection_request_timeout_seconds=float(_get(data_collection, "request_timeout_seconds", 20.0)),
        data_collection_max_retries=int(_get(data_collection, "max_retries", 3)),
        data_collection_retry_backoff_seconds=float(_get(data_collection, "retry_backoff_seconds", 1.0)),
        data_collection_clob_snapshot_limit=int(_get(data_collection, "clob_snapshot_limit", 200)),
        data_collection_polling_interval_seconds=float(_get(data_collection, "polling_interval_seconds", 5.0)),
        odds_provider_default_bookmaker_selection_mode=str(_get(odds_provider, "default_bookmaker_selection_mode", "priority")),
        odds_provider_bookmaker_priority=_list_of_strings(_get(odds_provider, "bookmaker_priority", ["pinnacle", "williamhill", "betonlineag", "coolbet", "casumo", "mybookieag"])),
        odds_provider_max_bookmakers_per_event=int(_get(odds_provider, "max_bookmakers_per_event", 5)),
        odds_provider_max_overround=float(_get(odds_provider, "max_overround", 0.08)),
        odds_provider_football_sport_keys=_list_of_strings(_get(odds_provider, "football_sport_keys", ["soccer_epl", "soccer_spain_la_liga", "soccer_germany_bundesliga", "soccer_italy_serie_a", "soccer_france_ligue_one", "soccer_uefa_champs_league", "soccer_uefa_europa_league", "soccer_usa_mls"])),
        odds_provider_multi_league_markets=",".join(_list_of_strings(_get(odds_provider, "multi_league_markets", ["h2h", "totals"]))),
        odds_provider_multi_league_regions=",".join(_list_of_strings(_get(odds_provider, "multi_league_regions", ["uk", "eu"]))),
        odds_provider_multi_league_odds_format=str(_get(odds_provider, "multi_league_odds_format", "decimal")),
        odds_provider_multi_league_bookmaker_selection_mode=str(_get(odds_provider, "multi_league_bookmaker_selection_mode", "priority")),
        matching_max_time_diff_minutes_reliable=int(_get(matching, "max_time_diff_minutes_reliable", 180)),
        matching_max_time_diff_minutes_enddate_fallback=int(_get(matching, "max_time_diff_minutes_enddate_fallback", 1440)),
        matching_allow_enddate_fallback_if_name_strong=bool(_get(matching, "allow_enddate_fallback_if_name_strong", True)),
        matching_require_orderbook_for_provider_matching=bool(_get(matching, "require_orderbook_for_provider_matching", True)),
        config_path=path,
        env_overrides=applied_env,
    )
    _assert_paper_only(cfg)
    return cfg


def load_settings(project_root: Path | None = None) -> Settings:
    """Compatibility facade backed by the effective YAML config."""
    root = project_root or _resolve_project_root(None, None)
    cfg = load_effective_config(project_root=root)
    return Settings(
        data_dir=cfg.resolved_data_dir(root),
        gamma_base_url=cfg.gamma_base_url,
        clob_base_url=cfg.clob_base_url,
        clob_ws_url=cfg.clob_ws_url,
        paper_only=cfg.paper_mode and not cfg.live_trading_enabled,
        effective_config=cfg,
    )


def config_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(_canonicalize(payload), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _assert_paper_only(cfg: EffectiveConfig) -> None:
    if not cfg.paper_mode:
        raise ValueError("paper_mode must remain true; real trading is intentionally unsupported")
    if cfg.live_trading_enabled:
        raise ValueError("live_trading_enabled must remain false; real trading is intentionally unsupported")
    if cfg.allow_shorting:
        # Shorting in paper can be enabled later intentionally, but keep the first
        # real-data hardening pass conservative.
        raise ValueError("allow_shorting must remain false for the current paper-only scaffold")


def _resolve_project_root(project_root: Path | None, config_path: Path | None) -> Path:
    if project_root is not None:
        return Path(project_root)
    if config_path is not None:
        return Path(config_path).resolve().parents[1]
    cwd = Path.cwd()
    for candidate in (cwd, *cwd.parents):
        if (candidate / "config" / "config.yaml").exists():
            return candidate
    return cwd


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"config file not found: {path}")
    try:  # Prefer PyYAML when available, but keep smoke tests dependency-light.
        import yaml  # type: ignore

        loaded = yaml.safe_load(path.read_text()) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"config root must be a mapping: {path}")
        return loaded
    except ModuleNotFoundError:
        return _parse_simple_yaml(path.read_text())


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if stripped.startswith("-"):
            continue
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if value == "":
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_scalar(value)
    return root


def _parse_scalar(value: str) -> Any:
    lower = value.lower()
    if lower in {"true", "false"}:
        return lower == "true"
    if lower in {"null", "none", "~"}:
        return None
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        if any(ch in value for ch in (".", "e", "E")):
            return float(value)
        return int(value)
    except ValueError:
        return value


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key, {})
    return value if isinstance(value, Mapping) else {}


def _get(section: Mapping[str, Any], key: str, default: Any) -> Any:
    value = section.get(key, default)
    return default if value is None else value


def _set_nested(data: dict[str, Any], keys: tuple[str, str], value: Any) -> None:
    first, second = keys
    section = data.setdefault(first, {})
    if not isinstance(section, dict):
        section = {}
        data[first] = section
    section[second] = value


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def _list_of_strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    text = str(value).strip()
    return [text] if text else []


def _canonicalize(value: Any) -> Any:
    if isinstance(value, Path):
        return _stable_path(value)
    if isinstance(value, Mapping):
        return {str(k): _canonicalize(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonicalize(item) for item in value]
    return value


def _stable_path(path: Path) -> str:
    return path.as_posix()


__all__ = [
    "EffectiveConfig",
    "Settings",
    "config_hash",
    "load_effective_config",
    "load_settings",
]
