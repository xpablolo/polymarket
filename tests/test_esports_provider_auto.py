from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd

from pm_sports.config import load_effective_config
from pm_sports.research.esports import esports_provider_auto as auto
from pm_sports.research.esports.providers.base import (
    NORMALIZED_ODDS_COLUMNS,
    ProviderDiscoveryResult,
    ProviderHealthResult,
)

PROVIDER_ENV_KEYS = ["ODDS_PAPI_KEY", "OPTICODDS_API_KEY", "PANDASCORE_TOKEN", "ABIOS_API_KEY"]
FORBIDDEN_SECRET_TERMS = [
    "FAKE_SECRET_VALUE",
    "Authorization",
    "authorization",
    "Bearer",
    "bearer",
    "api_key",
    "apikey",
    "secret",
]


def _cfg(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def _odds_df(provider: str, mode: str, *, rows: int = 2, game: str = "counter_strike") -> pd.DataFrame:
    base_rows = [
        {
            "provider": provider,
            "provider_mode": mode,
            "provider_event_id": "evt-real-1",
            "sport_key": game,
            "game_key": game,
            "game_title": game,
            "league": "ESL",
            "tournament": "ESL",
            "event_name": "NAVI vs G2",
            "team_a": "NAVI",
            "team_b": "G2",
            "home_team": "NAVI",
            "away_team": "G2",
            "start_time": "2026-05-03T12:00:00Z",
            "market_type": "h2h",
            "market_subtype": "series_winner",
            "bookmaker": "book",
            "outcome": outcome,
            "decimal_odds": odds,
            "line": "",
            "handicap": "",
            "map_number": "",
            "raw_json": "{}",
            "bookmaker_key": "book",
            "external_group_id": "grp-1",
            "implied_prob_raw": 1 / odds,
            "implied_prob_devigged": devig,
            "valid_market_group": True,
            "overround": 0.02,
        }
        for outcome, odds, devig in [("NAVI", 1.8, 0.55), ("G2", 2.2, 0.45)]
    ]
    return pd.DataFrame(base_rows[:rows], columns=NORMALIZED_ODDS_COLUMNS)


def _provider_class(name: str, *, real: bool, odds_capable: bool = True, odds_rows: int = 2):
    class Provider:
        metadata_only = not odds_capable
        default_games = ["counter_strike"]
        default_markets = ["series_winner"]

        def __init__(self, config: Any | None = None) -> None:
            self.name = name
            self.odds_capable = odds_capable

        def has_credentials(self) -> bool:
            return real

        def healthcheck(self) -> ProviderHealthResult:
            return ProviderHealthResult(name, "READY" if real else "NO_KEY", real, real)

        def discover_supported_games(self, *, games=None, markets=None, mock: bool = False) -> ProviderDiscoveryResult:
            return ProviderDiscoveryResult(
                provider=name,
                provider_key_present=real,
                real_mode_available=real,
                mock_mode_available=mock,
                games_supported=list(games or ["counter_strike"]),
                markets_supported=list(markets or ["series_winner"]),
                coverage_sufficient=True,
            )

        def fetch_events(self, *, games: list[str], mode: str = "auto") -> list[dict[str, Any]]:
            if mode == "real" and not real:
                raise RuntimeError("NO_REAL")
            return [{"provider_event_id": "evt-real-1"}]

        def fetch_odds(self, *, games: list[str], markets: list[str], mode: str = "auto") -> list[dict[str, Any]]:
            if mode == "real" and not real:
                raise RuntimeError("NO_REAL")
            return [{"provider_event_id": "evt-real-1"}]

        def normalize_odds(self, raw: list[dict[str, Any]], *, provider_mode: str) -> pd.DataFrame:
            if not odds_capable:
                return pd.DataFrame(columns=NORMALIZED_ODDS_COLUMNS)
            return _odds_df(name, provider_mode, rows=odds_rows)

    return Provider


def _assert_no_secret_payload(payload: Any) -> None:
    text = json.dumps(payload, default=str)
    for term in FORBIDDEN_SECRET_TERMS:
        assert term not in text


def test_no_key_providers_report_no_real_mode_and_not_callable(monkeypatch, tmp_path: Path):
    for key in PROVIDER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    result = auto.evaluate_providers(
        providers=["oddspapi", "opticodds", "pandascore", "abios"],
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=False,
        config=_cfg(tmp_path),
    )
    assert result["rows"]
    assert all(row["provider_key_present"] is False for row in result["rows"])
    assert all(row["real_api_callable"] is False for row in result["rows"])
    assert all(row["real_mode_available"] is False for row in result["rows"])
    assert all(row["provider_mode_evaluated"] == "none" for row in result["rows"])
    assert result["metrics"]["real_callable_count"] == 0


def test_fake_env_key_without_base_url_is_not_callable_and_key_not_persisted(monkeypatch, tmp_path: Path):
    for key in PROVIDER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ODDS_PAPI_KEY", "FAKE_SECRET_VALUE")
    result = auto.evaluate_providers(
        providers=["oddspapi"],
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=True,
        config=_cfg(tmp_path),
    )
    row = result["rows"][0]
    assert row["provider_key_present"] is True
    assert row["real_api_callable"] is False
    assert row["real_mode_available"] is False
    assert row["provider_mode_evaluated"] == "mock"
    assert row["decision"] == "NEED_REAL_ENDPOINT_CONFIG"
    _assert_no_secret_payload(result)
    for path in result["paths"].values():
        if Path(path).is_file():
            text = Path(path).read_text(encoding="utf-8")
            assert "FAKE_SECRET_VALUE" not in text
            assert "ODDS_PAPI_KEY" not in text


def test_auto_provider_chooses_best_real_callable_provider(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        auto,
        "PROVIDER_CLASSES",
        {
            "mocklow": _provider_class("mocklow", real=False, odds_rows=2),
            "realgood": _provider_class("realgood", real=True, odds_rows=2),
        },
    )
    monkeypatch.setattr(auto, "provider_priority", lambda config: ["mocklow", "realgood"])
    result = auto.collect_esports_odds_auto(
        provider_name="auto",
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=True,
        config=_cfg(tmp_path),
    )
    assert result["metrics"]["provider"] == "realgood"
    assert result["metrics"]["provider_mode"] == "real"
    assert result["metrics"]["fair_value_real_ready"] is True
    assert {row["provider_mode"] for row in result["rows"]} == {"real"}


def test_auto_falls_back_to_mock_only_when_enabled(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(auto, "PROVIDER_CLASSES", {"mockonly": _provider_class("mockonly", real=False, odds_rows=2)})
    monkeypatch.setattr(auto, "provider_priority", lambda config: ["mockonly"])
    allowed = auto.collect_esports_odds_auto(
        provider_name="auto",
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=True,
        config=_cfg(tmp_path / "allowed"),
    )
    blocked = auto.collect_esports_odds_auto(
        provider_name="auto",
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=False,
        config=_cfg(tmp_path / "blocked"),
    )
    assert allowed["metrics"]["provider"] == "mockonly"
    assert allowed["metrics"]["provider_mode"] == "mock"
    assert allowed["metrics"]["fair_value_real_ready"] is False
    assert blocked["metrics"]["provider"] == "none"
    assert blocked["metrics"]["provider_mode"] == "none"
    assert blocked["rows"] == []


def test_provider_ranking_prefers_odds_capable_over_metadata_only_pandascore(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        auto,
        "PROVIDER_CLASSES",
        {
            "pandascore": _provider_class("pandascore", real=True, odds_capable=False, odds_rows=0),
            "oddspapi": _provider_class("oddspapi", real=True, odds_capable=True, odds_rows=2),
        },
    )
    monkeypatch.setattr(auto, "provider_priority", lambda config: ["pandascore", "oddspapi"])
    result = auto.collect_esports_odds_auto(
        provider_name="auto",
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=False,
        config=_cfg(tmp_path),
    )
    assert result["metrics"]["provider"] == "oddspapi"
    decisions = {row["provider"]: row["decision"] for row in result["evaluation"]["rows"]}
    assert decisions["pandascore"] == "READY_FOR_EVENT_METADATA_ONLY"


def test_overlap_blocks_fair_value_when_provider_mode_mock(tmp_path: Path):
    cfg = _cfg(tmp_path)
    odds_csv = tmp_path / "mock_odds.csv"
    pm_csv = tmp_path / "pm.csv"
    _odds_df("mockonly", "mock").to_csv(odds_csv, index=False)
    pd.DataFrame([
        {
            "market_id": "pm-1",
            "question": "Will NAVI beat G2?",
            "slug": "navi-g2",
            "game_title": "counter_strike",
            "market_subtype": "series_winner",
            "esports_supported_for_matching": "true",
        }
    ]).to_csv(pm_csv, index=False)
    result = auto.provider_overlap(provider_odds_csv=odds_csv, pm_esports_csv=pm_csv, config=cfg)
    assert result["metrics"]["provider_mode"] == "mock"
    assert result["metrics"]["fair_value_allowed"] is False
    assert result["metrics"]["matched_event_candidates"] >= 1


def test_lifecycle_mock_output_cannot_emit_real_would_open_buy(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        auto,
        "collect_esports_odds_auto",
        lambda **kwargs: {"metrics": {"provider": "mockonly", "provider_mode": "mock"}, "rows": [], "paths": {}},
    )
    monkeypatch.setattr(
        auto,
        "build_esports_fair_value_rows",
        lambda *args, **kwargs: ([{"paper_preview_action": "WOULD_OPEN_BUY", "fair_value_real_ready": True}], {"matched": [{}]}),
    )
    monkeypatch.setattr(auto, "save_esports_fair_value_report", lambda *args, **kwargs: {"paths": {}})
    monkeypatch.setattr(auto, "load_esports_aliases", lambda: {})

    def fake_collect(config, market_limit, orderbook_limit):
        return {"markets": [{"market_id": "pm-1"}], "orderbooks": [], "paths": {}}

    import pm_sports.research.esports.esports_universe as universe

    monkeypatch.setattr(universe, "collect_esports_markets_and_orderbooks", fake_collect)
    result = auto.esports_provider_lifecycle_auto(
        provider_name="auto",
        games=["counter_strike"],
        markets=["series_winner"],
        market_limit=1,
        orderbook_limit=1,
        mock_if_no_key=True,
        config=_cfg(tmp_path),
    )
    assert result["metrics"]["provider_mode"] == "mock"
    assert result["metrics"]["fair_value_real_ready"] is False
    assert result["metrics"]["would_open_buy_count_real"] == 0
    assert result["rows"][0]["paper_preview_action"] == "MOCK_WOULD_OPEN_BUY_QA_ONLY"
    assert result["rows"][0]["fair_value_real_ready"] is False


def test_metadata_and_report_payloads_have_no_key_or_auth_terms(monkeypatch, tmp_path: Path):
    for key in PROVIDER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ODDS_PAPI_KEY", "FAKE_SECRET_VALUE")
    result = auto.collect_esports_odds_auto(
        provider_name="oddspapi",
        games=["counter_strike"],
        markets=["series_winner"],
        mock_if_no_key=True,
        config=_cfg(tmp_path),
    )
    _assert_no_secret_payload(result)
    paths = list(result["paths"].values()) + list(result["evaluation"]["paths"].values())
    for path in paths:
        if Path(path).is_file():
            text = Path(path).read_text(encoding="utf-8")
            for term in FORBIDDEN_SECRET_TERMS:
                assert term not in text
