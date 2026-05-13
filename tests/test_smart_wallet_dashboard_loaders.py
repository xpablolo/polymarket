from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from pm_sports.dashboard.smart_wallet_components import (
    dataframe_render_kwargs,
    format_int,
    format_money,
    prepare_dataframe_for_streamlit,
    safe_dataframe,
    short_addr,
)
from pm_sports.dashboard.smart_wallet_loaders import (
    discover_batch_runs,
    discover_smart_wallet_runs,
    load_run_artifacts,
    normalize_columns,
)
from pm_sports.dashboard.smart_wallet_metrics import compute_research_gate


def test_discover_runs_excludes_batch_roots_but_keeps_nested_runs(tmp_path: Path):
    base = tmp_path / "smart_wallets"
    standalone = base / "0xstandalone_20260504T000000Z"
    standalone.mkdir(parents=True)
    (standalone / "smart_wallet_report.md").write_text("# report", encoding="utf-8")

    batch = base / "batch_20260504T000001Z"
    nested_run = batch / "0xnested_20260504T000002Z"
    nested_run.mkdir(parents=True)
    (batch / "smart_wallet_batch_summary.csv").write_text("condition_id,status\n0x1,OK\n", encoding="utf-8")
    (nested_run / "smart_wallet_profiles.csv").write_text("proxy_wallet,condition_id\n0xwallet,0x1\n", encoding="utf-8")

    runs = discover_smart_wallet_runs(base)
    batches = discover_batch_runs(base)

    assert standalone in runs
    assert nested_run in runs
    assert batch not in runs
    assert batches == [batch]


def test_load_run_artifacts_missing_files_gracefully(tmp_path: Path):
    run_dir = tmp_path / "empty_run"
    run_dir.mkdir()

    artifacts = load_run_artifacts(run_dir)

    assert artifacts["metadata_json"] == {}
    assert artifacts["report_md"] == ""
    assert artifacts["positions_df"].empty
    assert artifacts["markouts_df"].empty


def test_short_addr():
    assert short_addr("0x1234567890abcdef") == "0x1234…cdef"
    assert short_addr("short") == "short"
    assert short_addr("") == "—"


def test_format_helpers():
    assert format_money(1234567.89) == "$1,234,567.89"
    negative_money = format_money(-1234.5)
    assert "1,234.50" in negative_money
    assert "-" in negative_money
    assert format_int(1234567) == "1,234,567"


def test_prepare_dataframe_for_streamlit_handles_mixed_object_columns():
    huge_token_id = "43889837704921943602129552041255395513071720425649671529770476058291309149178"
    source = pd.DataFrame(
        {
            "asset": [int(huge_token_id), huge_token_id],
            "token_id": [huge_token_id, None],
            "mixed": ["plain", ["list", 1]],
            "payload": [{"b": 2, "a": 1}, {"nested": ["x", "y"]}],
            "amount": [Decimal("12.34"), Decimal("56.78")],
            "timestamp": [pd.Timestamp("2026-05-04T12:00:00Z"), pd.NaT],
            "floaty": [float("nan"), float("inf")],
            "mixed_int_str": [42, "42"],
        }
    )

    prepared = prepare_dataframe_for_streamlit(source)

    assert source.loc[0, "asset"] == int(huge_token_id)
    assert prepared.loc[0, "asset"] == huge_token_id
    assert prepared.loc[1, "token_id"] == ""
    assert prepared.loc[1, "mixed"] == '["list",1]'
    assert prepared.loc[0, "payload"] == '{"a":1,"b":2}'
    assert prepared.loc[0, "amount"] == 12.34
    assert prepared.loc[0, "timestamp"].startswith("2026-05-04T12:00:00")
    assert prepared.loc[0, "floaty"] is None
    assert prepared.loc[1, "floaty"] is None
    assert prepared.loc[0, "mixed_int_str"] == "42"


def test_prepare_dataframe_for_streamlit_pyarrow_conversion_if_available():
    pytest.importorskip("pyarrow")
    import pyarrow as pa

    huge_token_id = "73643808223712560089005665072556614529661430857220360744844215273522322771945"
    prepared = prepare_dataframe_for_streamlit(
        pd.DataFrame(
            {
                "asset": [int(huge_token_id)],
                "payload": [{"x": [1, 2, 3]}],
                "ts": [pd.Timestamp("2026-05-04T12:00:00Z")],
                "floaty": [float("inf")],
            }
        )
    )

    pa.Table.from_pandas(prepared)


def test_dataframe_render_kwargs_omits_none_height():
    kwargs = dataframe_render_kwargs(height=None, column_config=None)

    assert kwargs == {"use_container_width": True, "hide_index": True}
    assert "height" not in kwargs
    assert "column_config" not in kwargs


def test_safe_dataframe_omits_none_height_in_normal_and_fallback_paths(monkeypatch):
    calls: list[dict[str, object]] = []

    def normal_dataframe(_frame: pd.DataFrame, **kwargs: object) -> None:
        calls.append(kwargs)

    fake_streamlit = SimpleNamespace(
        caption=lambda _text: None,
        dataframe=normal_dataframe,
        info=lambda _text: None,
        warning=lambda _text: None,
    )
    monkeypatch.setitem(sys.modules, "streamlit", fake_streamlit)

    safe_dataframe(pd.DataFrame({"value": [1]}), title="Normal", height=None)

    assert len(calls) == 1
    assert "height" not in calls[0]

    calls.clear()

    def fallback_dataframe(_frame: pd.DataFrame, **kwargs: object) -> None:
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("force fallback")

    fake_streamlit.dataframe = fallback_dataframe

    safe_dataframe(pd.DataFrame({"value": [1]}), title="Fallback", height=None)

    assert len(calls) == 2
    assert "height" not in calls[0]
    assert "height" not in calls[1]


def test_compute_research_gate_gate_0_when_no_ok_markouts():
    artifacts = {
        "snapshot_coverage_json": {
            "asset_intersection_count": 2,
            "recommended_next_action": "READY_FOR_MARKOUTS",
            "likely_failure_reason": "READY_FOR_MARKOUTS",
            "timestamp_overlap": True,
        },
        "markouts_df": pd.DataFrame({"match_status": ["NO_SNAPSHOT_FOR_ASSET"], "condition_id": ["0x1"], "proxy_wallet": ["0xwallet"]}),
        "markout_summary_df": pd.DataFrame({"proxy_wallet": ["0xwallet"], "condition_id": ["0x1"], "n_marked_trades": [0]}),
        "required_windows_df": pd.DataFrame({"has_time_overlap": [True]}),
    }

    gate = compute_research_gate(artifacts)

    assert gate["level"] == 0
    assert gate["ok_markouts"] == 0
    assert "NO_OK_MARKOUTS" in gate["blocker"]


def test_compute_research_gate_gate_1_when_coverage_and_ok_markouts_exist():
    artifacts = {
        "snapshot_coverage_json": {
            "asset_intersection_count": 1,
            "recommended_next_action": "READY_FOR_MARKOUTS",
            "timestamp_overlap": True,
        },
        "markouts_df": pd.DataFrame({"match_status": ["OK"], "condition_id": ["0x1"], "proxy_wallet": ["0xwallet"]}),
        "markout_summary_df": pd.DataFrame({"proxy_wallet": ["0xwallet"], "condition_id": ["0x1"], "n_marked_trades": [1]}),
        "required_windows_df": pd.DataFrame({"has_time_overlap": [True]}),
    }

    gate = compute_research_gate(artifacts)

    assert gate["level"] == 1
    assert gate["asset_intersection_count"] == 1
    assert gate["time_overlap_ready"] is True
    assert gate["ok_markouts"] == 1


def test_normalize_columns_does_not_crash_and_coerces_known_columns():
    source = pd.DataFrame(
        [
            {
                "proxyWallet": "0xwallet",
                "conditionId": "0xcondition",
                "totalPnl": "12.5",
                "realizedPnl": "3.25",
                "hasTimeOverlap": "true",
            }
        ]
    )

    normalized = normalize_columns(source)

    assert normalized.loc[0, "proxy_wallet"] == "0xwallet"
    assert normalized.loc[0, "condition_id"] == "0xcondition"
    assert normalized.loc[0, "total_pnl"] == 12.5
    assert normalized.loc[0, "realized_pnl"] == 3.25
    assert normalized.loc[0, "has_time_overlap"] is True
