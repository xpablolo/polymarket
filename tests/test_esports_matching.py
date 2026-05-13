from pm_sports.research.esports.esports_matching import match_esports_markets, score_match


def market(**kw):
    base = {"sport":"esports","market_id":"m1","question":"Will NAVI beat G2 in CS2?","slug":"navi-g2-cs2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:00:00Z"}
    base.update(kw)
    return base


def group(**kw):
    base = {"group_id":"g1","home_team":"NAVI","away_team":"G2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:30:00Z","rows":[]}
    base.update(kw)
    return base


def test_matching_compatible():
    res = match_esports_markets([market()], [{"external_group_id":"g1","home_team":"NAVI","away_team":"G2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:30:00Z"}])
    assert len(res["matched"]) == 1


def test_duplicate_compatible_provider_groups_rejected_as_ambiguous():
    rows = [
        {"external_group_id":"g1","home_team":"NAVI","away_team":"G2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:30:00Z"},
        {"external_group_id":"g2","home_team":"NAVI","away_team":"G2","game_title":"counter_strike","market_subtype":"series_winner","start_time":"2026-05-03T12:30:00Z"},
    ]
    res = match_esports_markets([market()], rows)

    assert len(res["matched"]) == 0
    assert len(res["unmatched_polymarket"]) == 0
    assert len(res["unmatched_external"]) == 2
    assert len(res["possible_matches"]) == 2
    assert len(res["ambiguous_matches"]) == 1
    assert res["ambiguous_matches"][0]["reason"] == "AMBIGUOUS_MATCH"
    assert len(res["ambiguous_matches"][0]["candidates"]) == 2


def test_reject_subtype_map_vs_series_and_line():
    assert score_match(market(market_subtype="series_winner"), group(market_subtype="map_winner"), aliases={}, max_time_diff_minutes=240)["reason"] == "MARKET_SUBTYPE_MISMATCH"
    assert score_match(market(market_subtype="total_maps", pm_line="2.5"), group(market_subtype="total_maps", line="3.5"), aliases={}, max_time_diff_minutes=240)["reason"] == "LINE_MISMATCH"


def test_alias_needed_and_ambiguous_rejected():
    assert score_match(market(question="Will Team Liquid beat G2 in CS2?", slug="team-liquid-g2-cs2"), group(home_team="NAVI"), aliases={}, max_time_diff_minutes=240)["reason"] == "TEAM_ALIAS_NEEDED"
    assert score_match(market(market_subtype="player_prop"), group(market_subtype="player_prop"), aliases={}, max_time_diff_minutes=240)["reason"] == "UNSUPPORTED_MARKET_SUBTYPE"
