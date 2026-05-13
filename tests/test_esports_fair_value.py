from pm_sports.config import load_effective_config
from pm_sports.research.esports.esports_fair_value import resolve_esports_fair_probability, build_esports_fair_value_rows


def test_direct_and_complement_series_winner():
    rows = [{"outcome":"NAVI","devig_prob_by_bookmaker":0.6},{"outcome":"G2","devig_prob_by_bookmaker":0.4}]
    m = {"question":"Will NAVI win?","market_subtype":"series_winner"}
    assert resolve_esports_fair_probability(m, {"outcome":"Yes"}, rows)["fair_prob"] == 0.6
    assert resolve_esports_fair_probability(m, {"outcome":"No"}, rows)["fair_prob"] == 0.4


def test_total_maps_exact_line_and_unsupported():
    rows = [{"outcome":"Over","line":"2.5","devig_prob_by_bookmaker":0.55},{"outcome":"Under","line":"2.5","devig_prob_by_bookmaker":0.45}]
    m = {"question":"Total maps", "market_subtype":"total_maps", "pm_line":"2.5"}
    assert resolve_esports_fair_probability(m, {"outcome":"Over"}, rows)["fair_prob"] == 0.55
    bad = resolve_esports_fair_probability({"market_subtype":"total_rounds"}, {"outcome":"Over"}, rows)
    assert bad["reason"] == "UNSUPPORTED_MARKET_SUBTYPE"


def test_fee_preview_no_broker_metadata():
    cfg = load_effective_config()
    markets = [{"sport":"esports","market_id":"m1","question":"Will NAVI win?","slug":"navi-g2-cs2","game_title":"counter_strike","market_subtype":"series_winner","outcomes":["Yes","No"],"clobTokenIds":["t1","t2"],"start_time":"2026-05-03T12:00:00Z"}]
    books = [{"market_id":"m1","token_id":"t1","outcome":"Yes","best_ask":0.5,"best_bid":0.49}]
    provider = [{"external_group_id":"g1","home_team":"NAVI","away_team":"G2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:00:00Z","outcome":"NAVI","devig_prob_by_bookmaker":0.7},{"external_group_id":"g1","home_team":"NAVI","away_team":"G2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:00:00Z","outcome":"G2","devig_prob_by_bookmaker":0.3}]
    rows, _ = build_esports_fair_value_rows(markets, books, provider, cfg)
    assert rows and rows[0]["paper_preview_action"] in {"WOULD_OPEN_BUY", "NO_ACTION"}

def test_esports_safety_no_execution_imports():
    import inspect
    import pm_sports.research.esports.esports_fair_value as fv
    import pm_sports.research.esports.esports_odds_collection as oc
    source = inspect.getsource(fv) + inspect.getsource(oc)
    for forbidden in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner"]:
        assert forbidden not in source
