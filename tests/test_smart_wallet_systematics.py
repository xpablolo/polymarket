from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from pm_sports.dashboard.smart_wallet_loaders import load_run_artifacts
from pm_sports.research.smart_wallets.systematics import build_systematic_wallet_features, write_systematic_wallet_report


def _trade_rows(wallet: str, *, n: int, size: float = 10.0, start: str = "2026-05-04T10:00:00Z", spacing_seconds: int = 60, side: str = "BUY") -> list[dict[str, object]]:
    start_ts = pd.Timestamp(start)
    return [
        {
            "proxy_wallet": wallet,
            "condition_id": f"0xcondition{i % 2}",
            "asset": f"token{i % 3}",
            "outcome": "Yes" if i % 2 == 0 else "No",
            "side": side,
            "size": size,
            "price": 0.50 + (i % 3) * 0.01,
            "timestamp": (start_ts + pd.Timedelta(seconds=i * spacing_seconds)).isoformat().replace("+00:00", "Z"),
        }
        for i in range(n)
    ]


def test_repeated_trade_sizes_increase_repeated_size_ratio() -> None:
    trades = pd.DataFrame(
        [
            *_trade_rows("0xrepeat", n=4, size=10),
            {**_trade_rows("0xvaried", n=1, size=1)[0], "timestamp": "2026-05-04T11:00:00Z"},
            {**_trade_rows("0xvaried", n=1, size=2)[0], "timestamp": "2026-05-04T11:01:00Z"},
            {**_trade_rows("0xvaried", n=1, size=3)[0], "timestamp": "2026-05-04T11:02:00Z"},
            {**_trade_rows("0xvaried", n=1, size=4)[0], "timestamp": "2026-05-04T11:03:00Z"},
        ]
    )

    features = build_systematic_wallet_features(trades)
    repeat_ratio = features.loc[features["proxy_wallet"] == "0xrepeat", "repeated_size_ratio"].iloc[0]
    varied_ratio = features.loc[features["proxy_wallet"] == "0xvaried", "repeated_size_ratio"].iloc[0]

    assert repeat_ratio == pytest.approx(1.0)
    assert varied_ratio == pytest.approx(0.0)
    assert repeat_ratio > varied_ratio


def test_regular_timestamps_produce_low_interarrival_cv() -> None:
    trades = pd.DataFrame(_trade_rows("0xregular", n=6, spacing_seconds=60))

    features = build_systematic_wallet_features(trades)
    row = features.iloc[0]

    assert row["median_interarrival_seconds"] == pytest.approx(60.0)
    assert row["interarrival_cv"] == pytest.approx(0.0)


def test_low_sample_gets_low_sample_classification() -> None:
    trades = pd.DataFrame(_trade_rows("0xsmall", n=2))

    features = build_systematic_wallet_features(trades)
    row = features.iloc[0]

    assert bool(row["low_sample"]) is True
    assert row["classification"] == "LOW_SAMPLE"


def test_no_trades_handled_gracefully_from_profiles() -> None:
    profiles = pd.DataFrame(
        [
            {
                "proxy_wallet": "0xnotrades",
                "condition_id": "0xcondition",
                "sample_warning": "NO_TRADES_FOUND;LOW_SAMPLE",
                "realized_pnl": 12.5,
                "total_pnl": 20.0,
            }
        ]
    )

    features = build_systematic_wallet_features(pd.DataFrame(), profiles_df=profiles)
    row = features.iloc[0]

    assert row["proxy_wallet"] == "0xnotrades"
    assert row["n_trades"] == 0
    assert bool(row["no_trades_found"]) is True
    assert row["classification"] == "NO_TRADES_FOUND"
    assert row["systematic_behavior_score"] == pytest.approx(0.0)


def test_score_ranks_active_regular_wallet_above_one_off_wallet() -> None:
    active = _trade_rows("0xactive", n=10, size=10, spacing_seconds=60)
    one_off = _trade_rows("0xoneoff", n=1, size=1000, spacing_seconds=60)
    trades = pd.DataFrame([*active, *one_off])

    features = build_systematic_wallet_features(trades)
    active_score = features.loc[features["proxy_wallet"] == "0xactive", "systematic_behavior_score"].iloc[0]
    one_off_score = features.loc[features["proxy_wallet"] == "0xoneoff", "systematic_behavior_score"].iloc[0]

    assert active_score > one_off_score
    assert active_score >= 50.0


def test_systematic_report_files_written(tmp_path: Path) -> None:
    features = build_systematic_wallet_features(pd.DataFrame(_trade_rows("0xreport", n=6, size=10)))

    paths = write_systematic_wallet_report(features, tmp_path, title="Synthetic Systematics", context="unit-test")

    assert paths["features_csv"] == tmp_path / "smart_wallet_systematic_features.csv"
    assert paths["report_md"] == tmp_path / "smart_wallet_systematic_report.md"
    assert paths["features_csv"].exists()
    report = paths["report_md"].read_text(encoding="utf-8")
    assert "Top by systematic behavior score" in report
    assert "not proof of bot identity" in report
    assert "not tradable alpha" in report


def test_dashboard_loader_handles_systematic_features_file(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    features = build_systematic_wallet_features(pd.DataFrame(_trade_rows("0xloader", n=6, size=10)))
    features.to_csv(run_dir / "smart_wallet_systematic_features.csv", index=False)
    (run_dir / "smart_wallet_profiles.csv").write_text("proxy_wallet,condition_id,n_trades\n0xloader,0xcondition,6\n", encoding="utf-8")

    artifacts = load_run_artifacts(run_dir)
    loaded = artifacts["systematic_features_df"]

    assert not loaded.empty
    assert loaded.loc[0, "proxy_wallet"] == "0xloader"
    assert loaded.loc[0, "n_trades"] == 6
    assert loaded.loc[0, "low_sample"] is False
    assert "systematic_report_md" in artifacts
