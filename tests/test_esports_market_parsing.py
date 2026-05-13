from pm_sports.research.esports.esports_market_parsing import infer_game_title, infer_market_subtype, parse_esports_market, provider_subtype


def test_game_and_subtype_parsing_series_winner():
    parsed = parse_esports_market({"question": "Will NAVI beat G2 in CS2?", "outcomes": ["Yes", "No"]})
    assert parsed["is_esports"] is True
    assert parsed["game_title"] == "counter_strike"
    assert parsed["market_subtype"] == "series_winner"


def test_map_total_and_unsupported_props():
    assert infer_market_subtype("League of Legends total maps over 2.5") == "total_maps"
    assert infer_market_subtype("CS2 player kills over 20.5") == "player_props"
    assert infer_market_subtype("Will NAVI get first blood in CS2?") == "first_blood"


def test_provider_market_mapping_ambiguous_spreads():
    assert provider_subtype("h2h")[0] == "series_winner"
    assert provider_subtype("totals", point=2.5) == ("total_maps", "")
    assert provider_subtype("spreads", point=-1.5)[1] == "AMBIGUOUS_PROVIDER_MARKET"
