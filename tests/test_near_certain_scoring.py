from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research.near_certain.near_certain_filters import NearCertainConfig
from pm_sports.research.near_certain.near_certain_scoring import enrich_fee_aware_return


def test_fee_aware_return_computes():
    cfg = load_effective_config()
    row = enrich_fee_aware_return({"best_ask": 0.98, "category": "sports", "depth_top": 100, "hours_to_expiry": 24}, config=cfg, nc_config=NearCertainConfig())
    assert row["gross_return_if_correct"] == 0.020000000000000018
    assert row["estimated_fee_per_share"] > 0
    assert row["net_return_if_correct"] < row["gross_return_if_correct"]
    assert row["net_return_bps"] > 0
