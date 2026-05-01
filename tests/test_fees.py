import pytest

from pm_sports.execution.fees import fee_amount


def test_fee_amount_bounds():
    assert fee_amount(100, 0.01) == 1
    assert fee_amount(100, 0.01, minimum=2) == 2
    assert fee_amount(100, 0.01, maximum=0.5) == 0.5


def test_fee_amount_rejects_invalid_inputs():
    with pytest.raises(ValueError):
        fee_amount(-1, 0.01)
    with pytest.raises(ValueError):
        fee_amount(100, -0.01)
