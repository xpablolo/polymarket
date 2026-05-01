import math

import pytest

from pm_sports.math.odds_math import (
    american_to_decimal,
    american_to_probability,
    decimal_to_american,
    decimal_to_probability,
    devig_multiplicative,
    devig_power,
    expected_value,
    kelly_fraction,
    normalize_probabilities,
    overround,
    probability_to_decimal,
)


def test_decimal_and_american_conversions():
    assert decimal_to_probability(2.0) == 0.5
    assert probability_to_decimal(0.25) == 4.0
    assert american_to_decimal(150) == 2.5
    assert american_to_decimal(-200) == 1.5
    assert decimal_to_american(2.5) == 150
    assert decimal_to_american(1.5) == -200
    assert math.isclose(american_to_probability(-200), 2 / 3)


def test_devig_multiplicative_removes_overround_mapping():
    odds = {"home": 1.80, "away": 2.00}
    raw = {"home": 1 / 1.80, "away": 1 / 2.00}
    assert overround(raw) > 0
    fair = devig_multiplicative(odds)
    assert set(fair) == {"home", "away"}
    assert math.isclose(sum(fair.values()), 1.0)
    assert fair["home"] > fair["away"]


def test_devig_power_sums_to_one():
    fair = devig_power([1.75, 2.10])
    assert math.isclose(sum(fair), 1.0, abs_tol=1e-8)


def test_expected_value_and_kelly():
    assert expected_value(0.60, 0.50, "BUY") == pytest.approx(0.10)
    assert expected_value(0.40, 0.50, "SELL") == pytest.approx(0.10)
    assert kelly_fraction(0.60, 0.50, fraction=0.5) == pytest.approx(0.10)


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        decimal_to_probability(1.0)
    with pytest.raises(ValueError):
        normalize_probabilities([0, 0])
