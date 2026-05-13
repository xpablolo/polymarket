from pm_sports.research.near_certain.near_certain_resolution_risk import score_resolution_risk


def test_resolution_clarity_rewards_official_source():
    clear = score_resolution_risk({"question": "Will CPI be above 3% on May 15?", "description": "Official Bureau of Labor Statistics source", "best_ask": 0.98, "volume": 50000, "liquidity": 5000, "hours_to_expiry": 72, "net_return_if_correct": 0.01, "category": "economics"})
    vague = score_resolution_risk({"question": "Will it happen?", "description": "", "best_ask": 0.98, "volume": 50000, "liquidity": 5000, "hours_to_expiry": 72, "net_return_if_correct": 0.01, "category": "economics"})
    assert clear["confidence_score"] > vague["confidence_score"]
    assert clear["resolution_source_detected"]


def test_wording_risk_penalizes_ambiguous_terms():
    row = score_resolution_risk({"question": "Will a credible rumor be reported by social media?", "description": "appears may pending disputed", "best_ask": 0.98, "volume": 50000, "liquidity": 5000, "hours_to_expiry": 72, "net_return_if_correct": 0.01, "category": "politics"})
    assert "AMBIGUOUS_WORDING" in row["risk_flags"]
    assert "credible" in row["wording_risk_flags"]
