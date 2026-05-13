import json
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research.esports.esports_market_parsing import infer_game_title, infer_market_subtype, is_esports_text, parse_esports_market
from pm_sports.research.esports.esports_provider_alternatives import provider_options_rows
from pm_sports.research.esports.esports_provider_discovery import normalize_sports_rows
from pm_sports.research.esports.esports_odds_template import TEMPLATE_COLUMNS, build_esports_odds_template_rows
from pm_sports.research.esports.esports_universe import collect_esports_market_universe


class FakeGamma:
    def __init__(self, events=None, markets=None, sports=None, tags=None):
        self.events = events or []
        self.markets = markets or []
        self.sports = sports or []
        self.tags = tags or []

    def list_sports(self):
        return self.sports

    def list_tags(self):
        return self.tags

    def list_events(self, **params):
        return self.events

    def iter_active_markets(self, **params):
        return self.markets

    def list_markets(self, **params):
        return []


def test_cs2_lol_valorant_games_detected():
    assert infer_game_title("NAVI vs G2 CS2") == "counter_strike"
    assert infer_game_title("T1 vs Gen.G League of Legends LCK") == "league_of_legends"
    assert infer_game_title("Sentinels vs Fnatic VCT Valorant") == "valorant"


def test_tournament_keywords_and_false_positives():
    assert is_esports_text("BLAST Premier CS2")
    assert is_esports_text("IEM Dallas Counter-Strike")
    assert is_esports_text("VCT Masters Valorant")
    assert not is_esports_text("Bundesliga winner Bayern Munich")
    assert not is_esports_text("Presidential election winner")


def test_ambiguous_tournament_only_terms_are_not_confirmed_esports():
    for phrase in ("major", "ti", "worlds"):
        assert not is_esports_text(phrase)
        parsed = parse_esports_market({"question": phrase, "slug": phrase, "outcomes": ["Yes", "No"]})
        assert parsed["is_esports"] is False


def test_large_no_market_scan_handles_no_markets():
    cfg = load_effective_config()
    markets, meta = collect_esports_market_universe(FakeGamma(), cfg, market_limit=3000, event_limit=3000, include_sports_metadata=True, include_tags=True, include_slug_seeds=True)
    assert markets == []
    assert meta["normalized_count"] == 0


def test_confirmed_esports_market_with_token_ids_template_row():
    market = {"id": "m1", "question": "Will NAVI beat G2 in CS2?", "slug": "navi-g2-cs2", "outcomes": json.dumps(["Yes", "No"]), "clobTokenIds": json.dumps(["t1", "t2"]), "enableOrderBook": True, "active": True, "closed": False}
    cfg = load_effective_config()
    markets, _ = collect_esports_market_universe(FakeGamma(markets=[market]), cfg, market_limit=10)
    rows, skipped = build_esports_odds_template_rows(markets, [{"token_id": "t1", "best_bid": 0.4, "best_ask": 0.5, "mid": 0.45, "spread": 0.1, "depth_top": 10}])
    assert not skipped
    assert rows and rows[0]["pm_token_id"] == "t1"


def test_subtype_rules_supported_and_unsupported():
    assert infer_market_subtype("BO3 series winner NAVI vs G2 CS2") == "series_winner"
    assert infer_market_subtype("Map 1 winner NAVI vs G2 CS2") == "map_winner"
    assert infer_market_subtype("Total maps over 2.5 League of Legends") == "total_maps"
    assert infer_market_subtype("First blood in Valorant") == "first_blood"
    assert infer_market_subtype("Player kills over 20.5 CS2") == "player_props"


def test_the_odds_api_zero_esports_coverage_clear_status():
    rows = normalize_sports_rows([{"key": "soccer_germany_bundesliga", "group": "Soccer", "title": "Bundesliga"}, {"key": "politics_us_presidential_election_winner", "group": "Politics", "title": "President"}])
    assert [r for r in rows if r["is_esports_candidate"]] == []


def test_alternatives_rank_core_providers_without_calls():
    providers = [r["provider"] for r in provider_options_rows()]
    assert providers[:3] == ["PandaScore", "OddsPapi", "Abios"]


def test_manual_template_required_columns_and_skip_unsupported():
    markets = [
        {"market_id": "m1", "question": "Will NAVI beat G2 in CS2?", "game_title": "counter_strike", "market_type": "esports", "market_subtype": "series_winner", "outcomes": ["Yes"], "clobTokenIds": ["t1"]},
        {"market_id": "m2", "question": "Will NAVI get first blood in CS2?", "game_title": "counter_strike", "market_type": "esports", "market_subtype": "first_blood", "outcomes": ["Yes"], "clobTokenIds": ["t2"]},
    ]
    rows, skipped = build_esports_odds_template_rows(markets, [])
    assert set(TEMPLATE_COLUMNS).issubset(rows[0].keys())
    assert len(rows) == 1
    assert skipped[0]["reason"] == "UNSUPPORTED_SUBTYPE"


def test_esports_modules_no_execution_imports_or_auth_terms():
    root = Path("src/pm_sports/research/esports")
    text = "\n".join(p.read_text() for p in root.glob("*.py"))
    for forbidden in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner"]:
        assert forbidden not in text
