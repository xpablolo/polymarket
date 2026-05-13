"""Common read-only esports provider interfaces and normalization helpers."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

NORMALIZED_ODDS_COLUMNS = ["provider", "provider_mode", "provider_event_id", "sport_key", "game_key", "game_title", "league", "tournament", "event_name", "team_a", "team_b", "home_team", "away_team", "start_time", "market_type", "market_subtype", "bookmaker", "outcome", "decimal_odds", "line", "handicap", "map_number", "raw_json", "bookmaker_key", "external_group_id", "implied_prob_raw", "implied_prob_devigged", "valid_market_group", "overround"]
SECRET_KEYWORDS = ("api_key", "apikey", "authorization", "bearer", "secret", "private", "wallet", "auth", "password")

@dataclass
class ProviderDiscoveryResult:
    provider: str
    provider_key_present: bool
    real_mode_available: bool
    mock_mode_available: bool
    games_supported: list[str] = field(default_factory=list)
    markets_supported: list[str] = field(default_factory=list)
    coverage_sufficient: bool = False
    warnings: list[str] = field(default_factory=list)
    raw_json_path: str | None = None
    report_path: str | None = None

@dataclass
class ProviderHealthResult:
    provider: str
    status: str
    key_present: bool
    can_call_real_api: bool
    error_message: str = ""
    rate_limit_remaining: str | None = None
    safe_headers: dict[str, Any] = field(default_factory=dict)

class EsportsOddsProvider(Protocol):
    name: str
    def has_credentials(self) -> bool: ...
    def discover_supported_games(self, *, games: list[str] | None = None, markets: list[str] | None = None, mock: bool = False) -> ProviderDiscoveryResult: ...
    def fetch_events(self, *, games: list[str], mode: str = "auto") -> list[dict[str, Any]]: ...
    def fetch_odds(self, *, games: list[str], markets: list[str], mode: str = "auto") -> list[dict[str, Any]]: ...
    def normalize_odds(self, raw: list[dict[str, Any]], *, provider_mode: str) -> pd.DataFrame: ...
    def healthcheck(self) -> ProviderHealthResult: ...

def provider_config(config: Any, provider: str) -> dict[str, Any]:
    path = getattr(config, "config_path", None) or Path("config/config.yaml")
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except Exception:
        data = {}
    section = ((data.get("esports_providers") or {}).get(provider) or {}) if isinstance(data, dict) else {}
    return section if isinstance(section, dict) else {}

def provider_priority(config: Any) -> list[str]:
    path = getattr(config, "config_path", None) or Path("config/config.yaml")
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        values = ((data.get("esports_providers") or {}).get("priority") or [])
        return [str(v) for v in values] or ["oddspapi", "opticodds", "pandascore", "abios"]
    except Exception:
        return ["oddspapi", "opticodds", "pandascore", "abios"]

def sanitize_payload(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            low = str(key).lower()
            if any(secret in low for secret in SECRET_KEYWORDS) and low not in {"token_id", "clobtokenids"}:
                continue
            out[key] = sanitize_payload(item)
        return out
    if isinstance(value, list):
        return [sanitize_payload(item) for item in value]
    if isinstance(value, str) and ("bearer " in value.lower() or "authorization" in value.lower()):
        return "[REDACTED]"
    return value

def dataclass_dict(obj: Any) -> dict[str, Any]:
    return sanitize_payload(asdict(obj))

def key_present(env_key: str | None) -> bool:
    return bool(env_key and os.getenv(env_key))

def load_json_fixture(path: str | Path) -> list[dict[str, Any]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        return list(payload.get("events") or payload.get("odds") or [])
    return payload if isinstance(payload, list) else []

def normalize_fixture_rows(raw: list[dict[str, Any]], *, provider: str, provider_mode: str) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for event in raw:
        team_a = str(event.get("team_a") or event.get("home_team") or "")
        team_b = str(event.get("team_b") or event.get("away_team") or "")
        event_name = str(event.get("event_name") or f"{team_a} vs {team_b}".strip(" vs"))
        game_key = str(event.get("game_key") or event.get("sport_key") or "unknown")
        for market in event.get("markets") or []:
            mtype = str(market.get("market_type") or market.get("key") or market.get("market_subtype") or "")
            subtype = str(market.get("market_subtype") or mtype or "unknown")
            bookmaker = str(market.get("bookmaker") or market.get("bookmaker_key") or provider)
            group_rows: list[dict[str, Any]] = []
            for outcome in market.get("outcomes") or []:
                try:
                    odds = float(outcome.get("decimal_odds"))
                except Exception:
                    continue
                implied = 1.0 / odds if odds > 1 else None
                row = {"provider": provider, "provider_mode": provider_mode, "provider_event_id": str(event.get("provider_event_id") or event.get("id") or ""), "sport_key": game_key, "game_key": game_key, "game_title": str(event.get("game_title") or game_key), "league": str(event.get("league") or ""), "tournament": str(event.get("tournament") or event.get("league") or ""), "event_name": event_name, "team_a": team_a, "team_b": team_b, "home_team": team_a, "away_team": team_b, "start_time": str(event.get("start_time") or ""), "market_type": mtype, "market_subtype": subtype, "bookmaker": bookmaker, "outcome": str(outcome.get("name") or outcome.get("outcome") or ""), "decimal_odds": odds, "line": "" if market.get("line") is None else str(market.get("line")), "handicap": "" if market.get("handicap") is None else str(market.get("handicap")), "map_number": "" if market.get("map_number") is None else str(market.get("map_number")), "raw_json": json.dumps(sanitize_payload({"event": event.get("provider_event_id") or event.get("id"), "market": market, "outcome": outcome}), sort_keys=True, default=str), "bookmaker_key": str(market.get("bookmaker_key") or bookmaker).lower().replace(" ", "_"), "external_group_id": str(market.get("external_group_id") or ""), "implied_prob_raw": implied, "implied_prob_devigged": "", "valid_market_group": False, "overround": ""}
                group_rows.append(row)
            total = sum(float(r["implied_prob_raw"] or 0) for r in group_rows)
            valid = len(group_rows) >= 2 and total > 0
            group_id = str(market.get("external_group_id") or f"{provider}:{event.get('provider_event_id') or event.get('id')}:{subtype}:{market.get('line','')}:{market.get('map_number','')}:{bookmaker}")
            for row in group_rows:
                row["external_group_id"] = group_id
                row["overround"] = total - 1.0 if total else ""
                row["implied_prob_devigged"] = float(row["implied_prob_raw"]) / total if total else ""
                row["valid_market_group"] = valid
                rows.append(row)
    return pd.DataFrame(rows, columns=NORMALIZED_ODDS_COLUMNS)
