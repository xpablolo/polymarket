from __future__ import annotations
from typing import Any
import pandas as pd
from pm_sports.research.esports.providers.base import EsportsOddsProvider, ProviderDiscoveryResult, ProviderHealthResult, key_present, load_json_fixture, normalize_fixture_rows, provider_config

class FixtureBackedEsportsProvider(EsportsOddsProvider):
    name = "base"; env_key_default = ""; fixture_path = ""; odds_capable = True; metadata_only = False
    default_games = ["counter_strike", "league_of_legends", "dota2", "valorant"]
    default_markets = ["series_winner", "map_winner", "total_maps", "map_handicap"]
    def __init__(self, config: Any | None = None) -> None:
        self.config = config; cfg = provider_config(config, self.name) if config is not None else {}
        self.env_key = str(cfg.get("env_key") or self.env_key_default); self.base_url = cfg.get("base_url"); self.enabled = bool(cfg.get("enabled", True))
        self.supported_games = [str(g) for g in (cfg.get("supported_games") or self.default_games)]; self.supported_markets = list(self.default_markets)
    def has_credentials(self) -> bool: return key_present(self.env_key)
    def healthcheck(self) -> ProviderHealthResult:
        present = self.has_credentials()
        if not present: return ProviderHealthResult(self.name, "NO_KEY", False, False, "API key not present")
        if not self.base_url: return ProviderHealthResult(self.name, "REAL_ENDPOINT_NOT_CONFIGURED", True, False, "base_url/endpoint is not configured")
        return ProviderHealthResult(self.name, "READY_FOR_REAL_ODDS_TEST", True, True, safe_headers={})
    def discover_supported_games(self, *, games: list[str] | None = None, markets: list[str] | None = None, mock: bool = False) -> ProviderDiscoveryResult:
        wanted_games = games or self.supported_games; wanted_markets = markets or self.supported_markets
        games_supported = [g for g in wanted_games if g in self.supported_games]; markets_supported = [m for m in wanted_markets if m in self.supported_markets]
        health = self.healthcheck(); warnings = []
        if not self.has_credentials(): warnings.append("NO_KEY_MOCK_ONLY")
        elif not health.can_call_real_api: warnings.append(health.status)
        if self.metadata_only: warnings.append("ODDS_NOT_AVAILABLE_ON_PROVIDER_OR_PLAN")
        return ProviderDiscoveryResult(self.name, self.has_credentials(), health.can_call_real_api, True, games_supported, markets_supported, bool(games_supported and markets_supported and (self.odds_capable or self.metadata_only)), warnings)
    def fetch_events(self, *, games: list[str], mode: str = "auto") -> list[dict[str, Any]]:
        if mode == "real" and not self.healthcheck().can_call_real_api: raise RuntimeError(self.healthcheck().status)
        raw = load_json_fixture(self.fixture_path); return [e for e in raw if str(e.get("game_key") or e.get("sport_key")) in set(games)] or raw
    def fetch_odds(self, *, games: list[str], markets: list[str], mode: str = "auto") -> list[dict[str, Any]]:
        if self.metadata_only and mode == "real": raise RuntimeError("ODDS_NOT_AVAILABLE_ON_PROVIDER_OR_PLAN")
        if mode == "real" and not self.healthcheck().can_call_real_api: raise RuntimeError(self.healthcheck().status)
        out = []
        for event in self.fetch_events(games=games, mode=("real" if mode == "real" else "mock")):
            clone = dict(event); clone["markets"] = [m for m in event.get("markets", []) if str(m.get("market_subtype")) in set(markets)]
            if clone["markets"]: out.append(clone)
        return out
    def normalize_odds(self, raw: list[dict[str, Any]], *, provider_mode: str) -> pd.DataFrame:
        return normalize_fixture_rows(raw, provider=self.name, provider_mode=provider_mode)
