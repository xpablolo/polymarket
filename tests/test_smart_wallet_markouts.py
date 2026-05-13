from __future__ import annotations

import csv
import json
from dataclasses import asdict, fields
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.research.smart_wallets.diagnostics import (
    ASSET_INTERSECTION_AND_TIME_OVERLAP,
    ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP,
    MISSING_BBO as COVERAGE_MISSING_BBO,
    NO_ASSET_INTERSECTION,
    NO_SNAPSHOTS_LOADED,
    READY_FOR_MARKOUTS,
    COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS,
    EXTEND_COLLECTION_WINDOW,
    diagnose_snapshot_coverage,
    write_snapshot_coverage_diagnostics,
)
from pm_sports.research.smart_wallets.markouts import (
    NO_FUTURE_SNAPSHOT,
    NO_SNAPSHOT_FOR_ASSET,
    OK,
    SNAPSHOT_TOO_FAR,
    compute_trade_markouts,
    summarize_wallet_markouts,
)
from pm_sports.research.smart_wallets.reports import write_smart_wallet_markout_report
from pm_sports.research.smart_wallets.schemas import PriceSnapshot, WalletTrade
from pm_sports.research.smart_wallets.snapshot_manifest import build_required_snapshot_manifest


CONDITION_ID = "0xmarkout"


def _trade(*, wallet: str = "0xwallet", side: str = "BUY", asset: str = "token_yes", price: float = 0.40, size: float = 10.0, ts: str = "2026-05-04T10:00:00Z") -> WalletTrade:
    return WalletTrade(
        proxy_wallet=wallet,
        condition_id=CONDITION_ID,
        side=side,
        asset=asset,
        price=price,
        size=size,
        timestamp=ts,
        outcome="Yes",
        outcome_index=0,
        transaction_hash=f"tx-{wallet}-{side}-{price}-{size}-{ts}",
    )


def _snapshot(*, asset: str = "token_yes", ts: str = "2026-05-04T10:05:00Z", bid: float = 0.54, ask: float = 0.56) -> PriceSnapshot:
    return PriceSnapshot(
        asset_id=asset,
        token_id=asset,
        condition_id=CONDITION_ID,
        timestamp=ts,
        best_bid=bid,
        best_ask=ask,
        mid=(bid + ask) / 2,
        spread=ask - bid,
        source="synthetic",
    )


def test_buy_signed_positive_when_future_mid_above_trade_price():
    trade = _trade(side="BUY", price=0.45)
    markouts = compute_trade_markouts([trade], [_snapshot(bid=0.54, ask=0.56)], horizons_seconds=[300])

    assert markouts[0].match_status == OK
    assert markouts[0].signed_markout == pytest.approx(0.10)
    assert markouts[0].notional_markout == pytest.approx(1.0)


def test_sell_signed_positive_when_future_mid_below_trade_price():
    trade = _trade(side="SELL", price=0.60)
    markouts = compute_trade_markouts([trade], [_snapshot(bid=0.48, ask=0.50)], horizons_seconds=[300])

    assert markouts[0].match_status == OK
    assert markouts[0].signed_markout == pytest.approx(0.11)


def test_missing_future_snapshot_returns_no_future_snapshot():
    trade = _trade(ts="2026-05-04T10:00:00Z")
    early_snapshot = _snapshot(ts="2026-05-04T10:00:30Z")

    markouts = compute_trade_markouts([trade], [early_snapshot], horizons_seconds=[300])

    assert markouts[0].match_status == NO_FUTURE_SNAPSHOT


def test_wrong_asset_does_not_match():
    trade = _trade(asset="token_yes")
    markouts = compute_trade_markouts([trade], [_snapshot(asset="token_no")], horizons_seconds=[300])

    assert markouts[0].match_status == NO_SNAPSHOT_FOR_ASSET


def test_horizon_matching_uses_first_snapshot_at_or_after_target_not_before():
    trade = _trade(price=0.40)
    before_target = _snapshot(ts="2026-05-04T10:04:59Z", bid=0.90, ask=0.92)
    after_target = _snapshot(ts="2026-05-04T10:05:01Z", bid=0.59, ask=0.61)

    markouts = compute_trade_markouts([trade], [after_target, before_target], horizons_seconds=[300])

    assert markouts[0].match_status == OK
    assert markouts[0].matched_snapshot_timestamp == "2026-05-04T10:05:01Z"
    assert markouts[0].signed_markout == pytest.approx(0.20)


def test_max_snapshot_lag_seconds_is_respected():
    trade = _trade(price=0.40)
    late_snapshot = _snapshot(ts="2026-05-04T10:07:01Z", bid=0.59, ask=0.61)

    markouts = compute_trade_markouts([trade], [late_snapshot], horizons_seconds=[300], max_snapshot_lag_seconds=120)

    assert markouts[0].match_status == SNAPSHOT_TOO_FAR
    assert markouts[0].signed_markout is None
    assert markouts[0].match_latency_seconds == pytest.approx(121.0)


def test_volume_weighted_markout_calculation():
    trades = [
        _trade(wallet="0xwallet", price=0.40, size=10, ts="2026-05-04T10:00:00Z"),
        _trade(wallet="0xwallet", price=0.50, size=30, ts="2026-05-04T10:01:00Z"),
    ]
    snapshots = [
        _snapshot(ts="2026-05-04T10:05:00Z", bid=0.49, ask=0.51),
        _snapshot(ts="2026-05-04T10:06:00Z", bid=0.44, ask=0.46),
    ]

    summaries = summarize_wallet_markouts(compute_trade_markouts(trades, snapshots, horizons_seconds=[300]))

    assert summaries[0].volume_weighted_markout_300s == pytest.approx(((0.10 * 10) + (-0.05 * 30)) / 40)
    assert summaries[0].notional_markout_300s == pytest.approx(-0.5)


def test_hit_rate_calculation():
    trades = [
        _trade(wallet="0xwallet", price=0.40, size=10, ts="2026-05-04T10:00:00Z"),
        _trade(wallet="0xwallet", price=0.50, size=10, ts="2026-05-04T10:01:00Z"),
        _trade(wallet="0xwallet", price=0.55, size=10, ts="2026-05-04T10:02:00Z"),
    ]
    snapshots = [
        _snapshot(ts="2026-05-04T10:05:00Z", bid=0.49, ask=0.51),
        _snapshot(ts="2026-05-04T10:06:00Z", bid=0.54, ask=0.56),
        _snapshot(ts="2026-05-04T10:07:00Z", bid=0.49, ask=0.51),
    ]

    summaries = summarize_wallet_markouts(compute_trade_markouts(trades, snapshots, horizons_seconds=[300]))

    assert summaries[0].hit_rate_300s == pytest.approx(2 / 3)


def test_markout_report_files_created_in_tmp_path(tmp_path: Path):
    trades = [_trade(price=0.45)]
    markouts = compute_trade_markouts(trades, [_snapshot()], horizons_seconds=[300])
    summaries = summarize_wallet_markouts(markouts)

    report = write_smart_wallet_markout_report(
        CONDITION_ID,
        trades,
        markouts,
        summaries,
        tmp_path,
        input_dir=tmp_path,
        price_source="synthetic",
        horizons_seconds=[300],
        max_snapshot_lag_seconds=120,
        price_metadata={"compatible_snapshots": 1, "files_loaded": ["synthetic"]},
    )

    assert report == tmp_path / "smart_wallet_markout_report.md"
    assert (tmp_path / "smart_wallet_trade_markouts.csv").exists()
    assert (tmp_path / "smart_wallet_markout_summary.csv").exists()
    assert "Top by markout_score" in report.read_text(encoding="utf-8")


def test_cli_smart_wallet_markouts_runs_with_synthetic_input_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    input_dir = tmp_path / "run"
    input_dir.mkdir()
    trade = _trade(wallet="0xcli", asset="token_cli", price=0.40, size=5)
    with (input_dir / "smart_wallet_trades.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[field.name for field in fields(WalletTrade)])
        writer.writeheader()
        writer.writerow(asdict(trade))
    (input_dir / "smart_wallet_profiles.csv").write_text("proxy_wallet,condition_id,n_trades\n0xcli,0xmarkout,1\n", encoding="utf-8")
    snapshot = {
        "token_id": "token_cli",
        "asset_id": "token_cli",
        "condition_id": CONDITION_ID,
        "timestamp": "2026-05-04T10:05:00Z",
        "bids": [{"price": "0.49", "size": "10"}],
        "asks": [{"price": "0.51", "size": "10"}],
    }
    (input_dir / "price_snapshots.jsonl").write_text(json.dumps(snapshot) + "\n", encoding="utf-8")

    exit_code = cli._fallback_main(
        [
            "smart-wallet-markouts",
            "--input-dir",
            str(input_dir),
            "--condition-id",
            CONDITION_ID,
            "--price-source",
            "auto",
            "--horizons",
            "300",
            "--max-snapshot-lag-seconds",
            "120",
        ]
    )
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "Smart wallet markouts" in output
    assert "ok_markouts: 1" in output
    assert (input_dir / "smart_wallet_trade_markouts.csv").exists()
    assert (input_dir / "smart_wallet_markout_summary.csv").exists()
    assert (input_dir / "smart_wallet_markout_report.md").exists()
    assert "markout_score_300s" in (input_dir / "smart_wallet_profiles.csv").read_text(encoding="utf-8")


def test_price_snapshot_loader_expands_local_polymarket_market_ws_jsonl(tmp_path: Path):
    from pm_sports.research.smart_wallets.price_sources import load_price_snapshots

    ws_path = tmp_path / "polymarket_market_ws_synthetic.jsonl"
    rows = [
        {
            "channel": "market",
            "parse_status": "parsed_json",
            "received_at": "2026-05-01T23:48:37.887222+00:00",
            "raw_json": [
                {
                    "asset_id": "token_snapshot",
                    "market": CONDITION_ID,
                    "timestamp": "1777679316640",
                    "bids": [{"price": "0.49", "size": "10"}],
                    "asks": [{"price": "0.51", "size": "10"}],
                }
            ],
        },
        {
            "channel": "market",
            "parse_status": "parsed_json",
            "received_at": "2026-05-01T23:48:39.651120+00:00",
            "raw_json": {
                "event_type": "price_change",
                "market": CONDITION_ID,
                "timestamp": "1777679319648",
                "price_changes": [
                    {"asset_id": "token_change", "best_bid": "0.53", "best_ask": "0.54", "price": "0.38", "side": "BUY", "size": "50"}
                ],
            },
        },
    ]
    ws_path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    snapshots, meta = load_price_snapshots(ws_path, condition_id=CONDITION_ID)

    assert meta["network_used"] is False
    assert meta["compatible_snapshots"] == 2
    assert [snapshot.asset_id for snapshot in snapshots] == ["token_snapshot", "token_change"]
    assert snapshots[0].condition_id == CONDITION_ID
    assert snapshots[0].mid == pytest.approx(0.50)
    assert snapshots[1].best_bid == pytest.approx(0.53)
    assert snapshots[1].best_ask == pytest.approx(0.54)


def test_snapshot_coverage_diagnoses_no_snapshots():
    diagnostics = diagnose_snapshot_coverage([_trade()], [], condition_id=CONDITION_ID)

    assert diagnostics["n_trades"] == 1
    assert diagnostics["n_snapshots"] == 0
    assert diagnostics["likely_failure_reason"] == NO_SNAPSHOTS_LOADED


def test_snapshot_coverage_diagnoses_non_overlapping_assets():
    diagnostics = diagnose_snapshot_coverage([_trade(asset="token_yes")], [_snapshot(asset="token_no", ts="2026-05-04T10:00:00Z")], condition_id=CONDITION_ID)

    assert diagnostics["asset_intersection_count"] == 0
    assert diagnostics["missing_trade_assets"] == ["token_yes"]
    assert diagnostics["likely_failure_reason"] == NO_ASSET_INTERSECTION


def test_snapshot_coverage_diagnoses_matching_asset_without_time_overlap():
    diagnostics = diagnose_snapshot_coverage([_trade(ts="2026-05-04T10:00:00Z")], [_snapshot(ts="2026-05-04T11:00:00Z")], condition_id=CONDITION_ID)

    assert diagnostics["asset_intersection_count"] == 1
    assert diagnostics["timestamp_overlap"] is False
    assert diagnostics["likely_failure_reason"] == ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP


def test_snapshot_coverage_diagnoses_matching_asset_with_time_overlap():
    diagnostics = diagnose_snapshot_coverage([_trade(ts="2026-05-04T10:00:00Z")], [_snapshot(ts="2026-05-04T10:00:00Z")], condition_id=CONDITION_ID)

    assert diagnostics["asset_intersection_count"] == 1
    assert diagnostics["timestamp_overlap"] is True
    assert diagnostics["relevant_snapshots_with_bbo_count"] == 1
    assert diagnostics["likely_failure_reason"] == ASSET_INTERSECTION_AND_TIME_OVERLAP


def test_snapshot_coverage_diagnoses_missing_bbo():
    bad_snapshot = PriceSnapshot(asset_id="token_yes", token_id="token_yes", condition_id=CONDITION_ID, timestamp="2026-05-04T10:00:00Z")

    diagnostics = diagnose_snapshot_coverage([_trade(ts="2026-05-04T10:00:00Z")], [bad_snapshot], condition_id=CONDITION_ID)

    assert diagnostics["asset_intersection_count"] == 1
    assert diagnostics["timestamp_overlap"] is True
    assert diagnostics["relevant_snapshots_missing_bbo_count"] == 1
    assert diagnostics["likely_failure_reason"] == COVERAGE_MISSING_BBO


def test_snapshot_coverage_writer_creates_json_csv_and_markdown(tmp_path: Path):
    result = write_snapshot_coverage_diagnostics(
        [_trade(ts="2026-05-04T10:00:00Z")],
        [_snapshot(ts="2026-05-04T10:00:00Z")],
        tmp_path,
        condition_id=CONDITION_ID,
        price_metadata={"price_source": "synthetic", "compatible_snapshots": 1, "network_used": False},
    )

    assert result["diagnostics"]["likely_failure_reason"] == ASSET_INTERSECTION_AND_TIME_OVERLAP
    assert (tmp_path / "smart_wallet_snapshot_coverage.json").exists()
    assert (tmp_path / "smart_wallet_snapshot_coverage.csv").exists()
    report = tmp_path / "smart_wallet_snapshot_coverage_report.md"
    assert report.exists()
    assert "Plain-language explanation" in report.read_text(encoding="utf-8")


def test_cli_smart_wallet_snapshot_diagnose_runs_with_synthetic_input_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    input_dir = tmp_path / "run"
    input_dir.mkdir()
    trade = _trade(wallet="0xcli", asset="token_cli", price=0.40, size=5, ts="2026-05-04T10:00:00Z")
    with (input_dir / "smart_wallet_trades.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[field.name for field in fields(WalletTrade)])
        writer.writeheader()
        writer.writerow(asdict(trade))
    snapshot = {
        "token_id": "token_cli",
        "asset_id": "token_cli",
        "condition_id": CONDITION_ID,
        "timestamp": "2026-05-04T10:00:00Z",
        "best_bid": "0.49",
        "best_ask": "0.51",
    }
    (input_dir / "price_snapshots.jsonl").write_text(json.dumps(snapshot) + "\n", encoding="utf-8")

    exit_code = cli._fallback_main(
        [
            "smart-wallet-snapshot-diagnose",
            "--input-dir",
            str(input_dir),
            "--condition-id",
            CONDITION_ID,
            "--price-source",
            "auto",
        ]
    )
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "Smart wallet snapshot coverage diagnostics" in output
    assert "asset_intersection_count: 1" in output
    assert "likely_failure_reason: ASSET_INTERSECTION_AND_TIME_OVERLAP" in output
    assert (input_dir / "smart_wallet_snapshot_coverage.json").exists()


def test_required_snapshot_manifest_groups_by_asset_windows_and_string_token_ids():
    long_token = "1234567890123456789012345678901234567890"
    trades = [
        _trade(asset=long_token, price=0.40, size=2, ts="2026-05-04T10:00:00Z"),
        _trade(asset=long_token, price=0.50, size=3, ts="2026-05-04T10:10:00Z"),
        _trade(asset="token_no", price=0.20, size=5, ts="2026-05-04T10:05:00Z"),
    ]

    manifest = build_required_snapshot_manifest(trades, [60, 300], pre_buffer_seconds=10, post_buffer_seconds=120)
    rows = {row["asset"]: row for row in manifest.to_dict("records")}

    assert set(rows) == {long_token, "token_no"}
    assert rows[long_token]["asset"] == long_token
    assert isinstance(rows[long_token]["asset"], str)
    assert rows[long_token]["n_trades"] == 2
    assert rows[long_token]["required_start_ts"] == "2026-05-04T10:00:50+00:00"
    assert rows[long_token]["required_end_ts"] == "2026-05-04T10:17:00+00:00"
    assert rows[long_token]["total_trade_size"] == pytest.approx(5)
    assert rows[long_token]["gross_volume"] == pytest.approx(2 * 0.40 + 3 * 0.50)


def test_snapshot_coverage_recommends_collect_for_no_asset_intersection():
    diagnostics = diagnose_snapshot_coverage([_trade(asset="token_yes")], [_snapshot(asset="token_no", ts="2026-05-04T10:05:00Z")], condition_id=CONDITION_ID, horizons_seconds=[300])

    assert diagnostics["likely_failure_reason"] == NO_ASSET_INTERSECTION
    assert diagnostics["required_assets_count"] == 1
    assert diagnostics["assets_missing_snapshot_coverage"] == ["token_yes"]
    assert diagnostics["recommended_next_action"] == COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS


def test_snapshot_coverage_recommends_extend_for_asset_intersection_but_no_required_time_overlap():
    diagnostics = diagnose_snapshot_coverage([_trade(asset="token_yes", ts="2026-05-04T10:00:00Z")], [_snapshot(asset="token_yes", ts="2026-05-04T10:01:00Z")], condition_id=CONDITION_ID, horizons_seconds=[3600])

    assert diagnostics["likely_failure_reason"] == ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP
    assert diagnostics["assets_with_snapshot_coverage"] == ["token_yes"]
    assert diagnostics["assets_missing_time_overlap"] == ["token_yes"]
    assert diagnostics["recommended_next_action"] == EXTEND_COLLECTION_WINDOW


def test_snapshot_coverage_recommends_ready_for_markouts_when_required_window_covered():
    diagnostics = diagnose_snapshot_coverage([_trade(asset="token_yes", ts="2026-05-04T10:00:00Z")], [_snapshot(asset="token_yes", ts="2026-05-04T10:05:00Z")], condition_id=CONDITION_ID, horizons_seconds=[300], post_buffer_seconds=0)

    assert diagnostics["likely_failure_reason"] == ASSET_INTERSECTION_BUT_NO_TIME_OVERLAP
    assert diagnostics["assets_with_time_overlap"] == ["token_yes"]
    assert diagnostics["recommended_next_action"] == READY_FOR_MARKOUTS


def test_snapshot_coverage_writer_creates_manifest_files(tmp_path: Path):
    result = write_snapshot_coverage_diagnostics(
        [_trade(asset="token_yes", ts="2026-05-04T10:00:00Z")],
        [_snapshot(asset="token_yes", ts="2026-05-04T10:05:00Z")],
        tmp_path,
        condition_id=CONDITION_ID,
        price_metadata={"price_source": "synthetic", "compatible_snapshots": 1, "network_used": False},
    )

    assert (tmp_path / "smart_wallet_required_snapshot_assets.csv").exists()
    assert (tmp_path / "smart_wallet_required_snapshot_windows.csv").exists()
    assert (tmp_path / "smart_wallet_snapshot_manifest.json").exists()
    assert result["paths"]["snapshot_manifest_json"] == tmp_path / "smart_wallet_snapshot_manifest.json"


def test_cli_smart_wallet_build_snapshot_manifest_runs_with_synthetic_input_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    input_dir = tmp_path / "run"
    input_dir.mkdir()
    trade = _trade(wallet="0xcli", asset="token_cli", price=0.40, size=5, ts="2026-05-04T10:00:00Z")
    with (input_dir / "smart_wallet_trades.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[field.name for field in fields(WalletTrade)])
        writer.writeheader()
        writer.writerow(asdict(trade))

    exit_code = cli._fallback_main(
        [
            "smart-wallet-build-snapshot-manifest",
            "--input-dir",
            str(input_dir),
            "--horizons",
            "60,300",
            "--output-dir",
            str(input_dir),
        ]
    )
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "Smart wallet required snapshot manifest" in output
    assert "required_assets_count: 1" in output
    assert (input_dir / "smart_wallet_required_snapshot_assets.csv").exists()
    assert (input_dir / "smart_wallet_required_snapshot_windows.csv").exists()
    assert (input_dir / "smart_wallet_snapshot_manifest.json").exists()
    assert (input_dir / "smart_wallet_snapshot_manifest_report.md").exists()


def test_cli_smart_wallet_plan_snapshot_collection_writes_plan(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    input_dir = tmp_path / "run"
    input_dir.mkdir()
    trade = _trade(wallet="0xcli", asset="token_cli", price=0.40, size=5, ts="2026-05-04T10:00:00Z")
    with (input_dir / "smart_wallet_trades.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[field.name for field in fields(WalletTrade)])
        writer.writeheader()
        writer.writerow(asdict(trade))

    exit_code = cli._fallback_main(["smart-wallet-plan-snapshot-collection", "--input-dir", str(input_dir), "--horizons", "300"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "report-only" in output
    plan = input_dir / "smart_wallet_snapshot_collection_plan.md"
    assert plan.exists()
    assert "Historical markouts cannot be reconstructed" in plan.read_text(encoding="utf-8")
