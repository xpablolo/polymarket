import json
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research.esports.esports_provider_discovery import discover_esports_sports, normalize_sports_rows
from pm_sports.research.esports.esports_odds_collection import normalize_esports_odds, validate_esports_odds_groups


def test_discovery_filters_esports_mock(tmp_path):
    fixture = tmp_path / "sports.json"
    fixture.write_text(json.dumps([
        {"key":"esports_cs2","group":"Esports","title":"CS2","description":"Counter-Strike", "active": True},
        {"key":"soccer_epl","group":"Soccer","title":"EPL","description":"Football", "active": True},
    ]))
    cfg = load_effective_config()
    result = discover_esports_sports(provider="the_odds_api", config=cfg, mock=True, mock_fixture_path=fixture)
    assert result["metrics"]["sports_filtered"] == 1
    assert result["rows"][0]["key"] == "esports_cs2"


def test_no_coverage_report_rows_empty():
    rows = normalize_sports_rows([{"key":"soccer_epl", "group":"Soccer", "title":"EPL"}])
    assert [r for r in rows if r["is_esports_candidate"]] == []


def test_collect_mock_schema_normalization():
    raw = [{"id":"e1","sport_title":"CS2","home_team":"NAVI","away_team":"G2","commence_time":"2026-05-03T12:00:00Z","bookmakers":[{"key":"pinnacle","title":"Pinnacle","markets":[{"key":"h2h","outcomes":[{"name":"NAVI","price":1.8},{"name":"G2","price":2.0}]}]}]}]
    rows, warnings = normalize_esports_odds(raw, sport_key="esports_cs2")
    assert not warnings
    validated = validate_esports_odds_groups(rows)
    assert validated[0]["sport"] == "esports"
    assert validated[0]["market_subtype"] == "series_winner"
    assert validated[0]["valid_market_group"] is True

def test_esports_metadata_sanitized_no_auth_terms(tmp_path):
    cfg = load_effective_config()
    result = discover_esports_sports(provider="the_odds_api", config=cfg, mock=True, mock_fixture_path=Path("data/examples/the_odds_api_esports_sports_mock.json"))
    text = Path(result["paths"]["meta"]).read_text()
    assert "Authorization" not in text
    assert "Bearer" not in text
    assert "THE_ODDS_API_KEY" not in text
    assert "apiKey" not in text
