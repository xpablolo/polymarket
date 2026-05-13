from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from pm_sports.dashboard.smart_wallet_loaders import discover_universe_runs, load_universe_artifacts
from pm_sports.research.smart_wallets.universe.aggregation import (
    build_strategy_features,
    build_universe_outputs,
    build_wallet_features,
    build_watchlist,
    dedupe_trades,
    hhi_from_counts,
)


def _trade(wallet: str, condition: str, idx: int, *, size: float = 10.0, price: float = 0.50, side: str = "BUY") -> dict[str, object]:
    return {
        "proxy_wallet": wallet,
        "condition_id": condition,
        "asset": f"asset-{condition[-1]}",
        "side": side,
        "size": size,
        "price": price,
        "timestamp": f"2026-05-04T12:{idx % 60:02d}:00Z",
        "outcome": "YES",
        "transaction_hash": f"tx-{wallet}-{condition}-{idx}",
    }


def test_universe_aggregation_dedupes_trades_globally():
    rows = [
        _trade("0xwallet1", "0x" + "a" * 64, 1),
        _trade("0xwallet1", "0x" + "a" * 64, 1),
        _trade("0xwallet1", "0x" + "a" * 64, 2),
    ]

    deduped = dedupe_trades(rows)
    outputs = build_universe_outputs(pd.DataFrame(rows))

    assert len(deduped) == 2
    assert len(outputs["trades"]) == 2
    assert outputs["wallet_features"].loc[0, "total_trades"] == 2


def test_universe_aggregates_100_synthetic_wallets_correctly():
    condition = "0x" + "b" * 64
    rows = []
    for wallet_idx in range(100):
        wallet = f"0xwallet{wallet_idx:03d}"
        for trade_idx in range(5):
            rows.append(_trade(wallet, condition, trade_idx, size=10 + wallet_idx, side="BUY" if trade_idx % 2 == 0 else "SELL"))

    features = build_wallet_features(pd.DataFrame(rows))

    assert len(features) == 100
    assert set(features["total_trades"].unique()) == {5}
    assert features["proxy_wallet"].nunique() == 100
    assert features["total_gross_volume"].sum() > 0


def test_repeated_size_ratio_and_market_concentration_hhi():
    market_a = "0x" + "c" * 64
    market_b = "0x" + "d" * 64
    wallet = "0xrepeat"
    rows = []
    sizes = [10, 10, 10, 20, 20, 30]
    for idx, size in enumerate(sizes):
        rows.append(_trade(wallet, market_a if idx < 3 else market_b, idx, size=size, side="BUY" if idx % 2 else "SELL"))

    features = build_wallet_features(pd.DataFrame(rows))
    row = features.iloc[0]

    assert row["repeated_size_ratio"] == 0.5
    assert hhi_from_counts([3, 3]) == 0.5
    assert row["market_concentration_hhi"] == 0.5
    assert row["dominant_market_trade_ratio"] == 0.5


def test_watchlist_tiers_do_not_force_tier_a_for_one_market_high_activity():
    condition = "0x" + "e" * 64
    wallet = "0xbusyone"
    rows = []
    for idx in range(120):
        rows.append(_trade(wallet, condition, idx, size=100, price=0.60, side="BUY" if idx % 2 == 0 else "SELL"))
    wallet_features = build_wallet_features(pd.DataFrame(rows))
    strategy = build_strategy_features(wallet_features, pd.DataFrame(rows))
    watchlist = build_watchlist(strategy)

    assert "A" not in set(watchlist.get("tier", pd.Series(dtype=str)))
    assert not watchlist.empty
    assert set(watchlist["tier"]).issubset({"B", "C"})


def test_dashboard_loaders_can_load_universe_outputs(tmp_path: Path):
    run_dir = tmp_path / "smart_wallets" / "universe_scale_20260504T000000Z"
    run_dir.mkdir(parents=True)
    (run_dir / "universe_campaign_metadata.json").write_text(
        json.dumps({"total_unique_wallets": 2, "total_trades_collected": 3, "target_reached": False}),
        encoding="utf-8",
    )
    pd.DataFrame([{"condition_id": "0x" + "f" * 64, "selected_for_collection": True}]).to_csv(run_dir / "discovered_markets.csv", index=False)
    pd.DataFrame([{"condition_id": "0x" + "f" * 64, "status": "succeeded", "trades_written_new": 3}]).to_csv(run_dir / "universe_market_collection_summary.csv", index=False)
    pd.DataFrame([{"proxy_wallet": "0xwallet", "total_trades": 3}]).to_csv(run_dir / "smart_wallet_universe_wallet_features.csv", index=False)
    pd.DataFrame([{"proxy_wallet": "0xwallet", "classification": "LOW_SAMPLE", "total_trades": 3}]).to_csv(run_dir / "smart_wallet_universe_strategy_features.csv", index=False)
    pd.DataFrame([{"tier": "C", "proxy_wallet": "0xwallet", "classification": "LOW_SAMPLE"}]).to_csv(run_dir / "smart_wallet_universe_watchlist.csv", index=False)
    pd.DataFrame([{"proxy_wallet": "0xwallet", "condition_id": "0x" + "f" * 64, "size": 1, "price": 0.5}]).to_csv(run_dir / "universe_trades.csv", index=False)
    (run_dir / "smart_wallet_universe_conclusions.md").write_text("# conclusions", encoding="utf-8")

    runs = discover_universe_runs(tmp_path / "smart_wallets")
    artifacts = load_universe_artifacts(run_dir)

    assert runs == [run_dir]
    assert artifacts["universe_metadata_json"]["total_unique_wallets"] == 2
    assert len(artifacts["universe_wallet_features_df"]) == 1
    assert len(artifacts["universe_trades_df"]) == 1
    assert artifacts["universe_conclusions_md"].startswith("# conclusions")
