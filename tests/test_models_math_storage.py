import math

from pm_sports.math.elo import expected_score, update_elo
from pm_sports.math.event_impact import apply_probability_delta
from pm_sports.math.football_poisson import match_outcome_probabilities
from pm_sports.math.tournament_sim import simulate_knockout_round
from pm_sports.schemas import Market
from pm_sports.storage import Storage


def test_market_schema_clob_flag():
    market = Market(id="1", question="Q", enable_order_book=True, token_ids=["a"])
    assert market.is_clob_tradeable_market_data


def test_football_poisson_probabilities_sum_to_one():
    probs = match_outcome_probabilities(1.4, 1.1, max_goals=8)
    assert math.isclose(sum(probs.values()), 1.0)
    assert set(probs) == {"home", "draw", "away"}


def test_elo_and_tournament_helpers():
    exp = expected_score(1500, 1500)
    assert exp == 0.5
    assert update_elo(1500, exp, 1.0) > 1500
    assert simulate_knockout_round([("A", "B", 1.0)], seed=1) == ["A"]


def test_event_impact_clamps():
    assert apply_probability_delta(0.95, 0.10) == 1.0
    assert apply_probability_delta(0.05, -0.10) == 0.0


def test_storage_fallback_or_duckdb_roundtrip(tmp_path):
    storage = Storage(tmp_path)
    path = storage.save_markets([Market(id="1", question="Will X win?")])
    assert path.exists()
    rows = storage.load_markets()
    assert rows[0]["id"] == "1"
