"""Filtering and configuration for near-certain research candidates."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from pm_sports.config import EffectiveConfig

DEFAULT_KEYWORD_GROUPS = {
    "macro": ["cpi", "inflation", "fed", "fomc", "rate cut", "interest rate", "unemployment", "gdp", "jobs report", "payroll"],
    "crypto": ["bitcoin", "btc", "ethereum", "eth", "crypto", "sec", "etf", "binance", "coinbase"],
    "weather": ["hurricane", "temperature", "rain", "snow", "noaa", "weather", "storm", "landfall"],
    "resolution": ["resolve", "resolution", "official", "source", "deadline", "expiry", "settlement"],
}

@dataclass(frozen=True)
class NearCertainConfig:
    min_price: float = 0.97
    max_price: float = 0.995
    min_volume_24h: float = 0.0
    min_total_volume: float = 10_000.0
    min_liquidity: float = 1_000.0
    min_depth_top: float = 100.0
    min_net_return: float = 0.005
    max_days_to_expiry: float = 14.0
    min_hours_to_expiry: float = 1.0
    max_spread: float = 0.03
    estimated_slippage_per_share: float = 0.0
    include_categories: list[str] = field(default_factory=lambda: ["economics", "finance", "crypto", "politics", "weather", "sports", "other"])
    exclude_categories: list[str] = field(default_factory=lambda: ["culture", "entertainment"])
    keyword_groups: dict[str, list[str]] = field(default_factory=lambda: dict(DEFAULT_KEYWORD_GROUPS))
    manual_review_missing_expiry: bool = True


def load_near_certain_config(config: EffectiveConfig, *, overrides: Mapping[str, Any] | None = None) -> NearCertainConfig:
    data = read_near_certain_raw_config(config.config_path)
    merged: dict[str, Any] = {**data, **{k: v for k, v in (overrides or {}).items() if v is not None}}
    base = NearCertainConfig()
    kwargs: dict[str, Any] = {}
    for field_name in base.__dataclass_fields__:  # type: ignore[attr-defined]
        if field_name in merged:
            value = merged[field_name]
            if field_name in {"include_categories", "exclude_categories"}:
                value = [str(item).strip().lower() for item in _as_list(value) if str(item).strip()]
            elif field_name == "keyword_groups":
                value = _normalize_keyword_groups(value)
            elif isinstance(getattr(base, field_name), bool):
                value = bool(value)
            elif isinstance(getattr(base, field_name), float):
                value = float(value)
            kwargs[field_name] = value
    return replace(base, **kwargs)


def filter_candidate(row: dict[str, Any], cfg: NearCertainConfig) -> tuple[bool, str]:
    category = str(row.get("category") or "other").strip().lower() or "other"
    if cfg.include_categories and category not in set(cfg.include_categories):
        return False, "CATEGORY_NOT_INCLUDED"
    if category in set(cfg.exclude_categories):
        return False, "CATEGORY_EXCLUDED"
    if row.get("best_ask") in (None, ""):
        return False, "NO_BEST_ASK"
    ask = float(row["best_ask"])
    if ask < cfg.min_price:
        return False, "PRICE_BELOW_MIN"
    if ask > cfg.max_price:
        return False, "PRICE_ABOVE_MAX"
    spread = row.get("spread")
    if spread not in (None, "") and float(spread) > cfg.max_spread:
        return False, "SPREAD_TOO_WIDE"
    if float(row.get("depth_top") or 0.0) < cfg.min_depth_top:
        return False, "DEPTH_TOO_LOW"
    if float(row.get("volume_24h") or 0.0) < cfg.min_volume_24h:
        return False, "VOLUME_24H_TOO_LOW"
    if float(row.get("volume") or row.get("total_volume") or 0.0) < cfg.min_total_volume:
        return False, "TOTAL_VOLUME_TOO_LOW"
    if float(row.get("liquidity") or 0.0) < cfg.min_liquidity:
        return False, "LIQUIDITY_TOO_LOW"
    hours = row.get("hours_to_expiry")
    if hours in (None, ""):
        return False, "EXPIRY_MISSING_REVIEW" if cfg.manual_review_missing_expiry else "EXPIRY_MISSING_REJECT"
    hours_f = float(hours)
    if hours_f < cfg.min_hours_to_expiry:
        return False, "EXPIRY_TOO_SOON"
    if hours_f > cfg.max_days_to_expiry * 24.0:
        return False, "EXPIRY_TOO_FAR"
    if float(row.get("net_return_if_correct") or 0.0) < cfg.min_net_return:
        return False, "NET_RETURN_BELOW_MIN"
    return True, "PASS"


def detect_keyword_groups(text: str, cfg: NearCertainConfig) -> dict[str, list[str]]:
    hay = (text or "").lower()
    found: dict[str, list[str]] = {}
    for group, words in cfg.keyword_groups.items():
        hits = [word for word in words if str(word).lower() in hay]
        if hits:
            found[group] = hits
    return found


def parse_end_time(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def hours_to_expiry(end_time: Any, *, now: datetime | None = None) -> float | None:
    dt = parse_end_time(end_time)
    if not dt:
        return None
    current = now or datetime.now(timezone.utc)
    return (dt - current).total_seconds() / 3600.0


def read_near_certain_raw_config(path: Path | None) -> dict[str, Any]:
    if not path or not Path(path).exists():
        return {}
    try:
        import yaml  # type: ignore
        payload = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    section = payload.get("near_certain") if isinstance(payload, dict) else {}
    return section if isinstance(section, dict) else {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        return [item.strip() for item in value.split(",")]
    return []


def _normalize_keyword_groups(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return dict(DEFAULT_KEYWORD_GROUPS)
    groups = dict(DEFAULT_KEYWORD_GROUPS)
    for key, words in value.items():
        groups[str(key)] = [str(item).strip().lower() for item in _as_list(words) if str(item).strip()]
    return groups


def safe_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
