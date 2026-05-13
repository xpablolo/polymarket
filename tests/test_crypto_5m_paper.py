from __future__ import annotations

import csv
import json
from pathlib import Path

from pm_sports.research.crypto_5m.paper import (
    DEFAULT_PAPER_EXIT_POLICIES,
    ForwardPaperTracker,
    PaperExitTradeTracker,
    create_paper_exit_trackers_for_signal,
    rebuild_paper_exit_trades_from_snapshots,
    rebuild_paper_rows_from_snapshots,
    summarize_paper_exit_rows,
    summarize_paper_exit_strategies,
    summarize_paper_rows,
)
from pm_sports.research.crypto_5m.schemas import MarketSnapshot, NormalizedOrderBook, OverreactionSignal


def ob(token: str, bid: float | None, ask: float | None, ask_size: float = 10) -> NormalizedOrderBook:
    return NormalizedOrderBook(
        token,
        best_bid=bid,
        best_ask=ask,
        mid=(bid + ask) / 2 if bid is not None and ask is not None else None,
        spread=(ask - bid) if bid is not None and ask is not None else None,
        top_bid_size=10,
        top_ask_size=ask_size,
    )


def snap(ts_ms: int, down_bid: float | None, down_ask: float | None = 0.24, *, k_status: str = "valid_k") -> MarketSnapshot:
    return MarketSnapshot(
        "event",
        "btc-updown-5m-1000",
        "0xcond",
        ts_ms,
        ob("UP", 0.80, 0.84),
        ob("DOWN", down_bid, down_ask),
        price_to_beat_status=k_status,
        price_to_beat=100_000,
        btc_distance_bps=5.0,
        chainlink_ts_source=ts_ms - 1_000,
    )


def sig(*, bid: float | None = 0.18, ask: float | None = 0.24, signal_id: str = "sig1", ts_ms: int = 1_010_000, ask_size: float = 10) -> OverreactionSignal:
    return OverreactionSignal(
        signal_id,
        "event",
        "btc-updown-5m-1000",
        "0xcond",
        ts_ms,
        10,
        290,
        "Up",
        "UP",
        0.82,
        "Down",
        "DOWN",
        bid,
        ask,
        0.21 if bid is not None and ask is not None else None,
        (ask - bid) if bid is not None and ask is not None else None,
        ask_size,
        0.82,
        0.21,
        k_price=100_000,
        btc_distance_bps=5.0,
    )


def test_entry_reference_uses_underdog_ask_not_bid() -> None:
    tracker = ForwardPaperTracker(sig(bid=0.18, ask=0.24), signal_snapshot=snap(1_010_000, 0.18))
    assert tracker.row.entry_ask == 0.24
    assert tracker.row.entry_bid == 0.18
    assert tracker.row.best_exit_edge_cents == -0.06


def test_hit_plus_05_requires_future_bid_above_entry_ask_plus_05() -> None:
    tracker = ForwardPaperTracker(sig(ask=0.24), signal_snapshot=snap(1_010_000, 0.24))
    tracker.update(snap(1_015_000, 0.28))
    assert tracker.row.hit_plus_05c is False
    tracker.update(snap(1_016_000, 0.29))
    assert tracker.row.hit_plus_05c is True
    assert tracker.row.seconds_to_plus_05c == 6.0


def test_bid_to_bid_false_positive_is_not_counted_as_paper_win() -> None:
    tracker = ForwardPaperTracker(sig(bid=0.18, ask=0.24), signal_snapshot=snap(1_010_000, 0.18))
    tracker.update(snap(1_020_000, 0.23))  # +5c vs bid, still below ask + 5c
    assert tracker.row.hit_plus_05c is False
    assert tracker.row.best_exit_edge_cents == -0.01


def test_max_worst_final_bid_tracking() -> None:
    tracker = ForwardPaperTracker(sig(ask=0.24), signal_snapshot=snap(1_010_000, 0.20))
    tracker.update(snap(1_012_000, 0.19))
    tracker.update(snap(1_013_000, 0.33))
    tracker.update(snap(1_014_000, 0.27))
    assert tracker.row.max_exit_bid_after_entry == 0.33
    assert tracker.row.worst_exit_bid_after_entry == 0.19
    assert tracker.row.final_exit_bid_before_close == 0.27
    assert round(tracker.row.best_exit_edge_cents or 0, 6) == 0.09
    assert round(tracker.row.final_exit_edge_cents or 0, 6) == 0.03


def test_seconds_to_hit_absolute_bid_target() -> None:
    tracker = ForwardPaperTracker(sig(ask=0.24), signal_snapshot=snap(1_010_000, 0.22))
    tracker.update(snap(1_013_500, 0.30))
    tracker.update(snap(1_020_000, 0.35))
    assert tracker.row.hit_030 is True
    assert tracker.row.seconds_to_030 == 3.5
    assert tracker.row.seconds_to_035 == 10.0


def test_summary_win_rates_for_zero_signals() -> None:
    summary = summarize_paper_rows([])
    assert summary["overall"]["signals_count"] == 0
    assert summary["overall"]["win_rate_plus_05c"] is None
    assert summary["by_signal_type"] == {}


def test_summary_win_rates_for_mixed_wins_losses() -> None:
    win = ForwardPaperTracker(sig(signal_id="win", ask=0.20), signal_snapshot=snap(1_010_000, 0.20))
    win.update(snap(1_011_000, 0.26))
    loss = ForwardPaperTracker(sig(signal_id="loss", ask=0.20), signal_snapshot=snap(1_010_000, 0.20))
    loss.update(snap(1_011_000, 0.23))
    summary = summarize_paper_rows([win.row, loss.row])
    assert summary["overall"]["signals_count"] == 2
    assert summary["overall"]["win_rate_plus_05c"] == 0.5
    assert summary["overall"]["win_rate_plus_10c"] == 0.0


def test_grouping_by_signal_type_valid_k_and_clean_data() -> None:
    clean = ForwardPaperTracker(sig(signal_id="clean", ask_size=1_000), signal_snapshot=snap(1_010_000, 0.20), signal_type="official_80", valid_k=True)
    dirty = ForwardPaperTracker(sig(signal_id="dirty"), signal_snapshot=snap(1_010_000, 0.20, k_status="missing_open_tick"), signal_type="near_70", valid_k=False)
    summary = summarize_paper_rows([clean.row, dirty.row])
    assert summary["by_signal_type"]["official_80"]["signals_count"] == 1
    assert summary["by_valid_k"]["valid_k=True"]["signals_count"] == 1
    assert summary["by_clean_data"]["clean_data=False"]["signals_count"] == 1
    assert dirty.row.clean_data is False
    assert "missing_open_tick" in dirty.row.clean_reasons or "missing_k" in dirty.row.clean_reasons


def test_rebuild_paper_rows_from_existing_signals_and_snapshots() -> None:
    rows = rebuild_paper_rows_from_snapshots([sig(ask=0.24)], [snap(1_010_000, 0.18), snap(1_014_000, 0.30)])
    assert len(rows) == 1
    assert rows[0].entry_ask == 0.24
    assert rows[0].hit_plus_05c is True


def test_strategy_summary_groups_by_signal_type_and_live_edge() -> None:
    official = ForwardPaperTracker(sig(signal_id="official", ask=0.24), signal_snapshot=snap(1_010_000, 0.24), signal_type="official_80")
    official.update(snap(1_011_000, 0.29))
    threshold = ForwardPaperTracker(sig(signal_id="threshold", ask=0.20), signal_snapshot=snap(1_010_000, 0.20), signal_type="threshold_75")
    threshold.update(snap(1_011_000, 0.17))

    from pm_sports.research.crypto_5m.paper import summarize_paper_strategies

    strategies = summarize_paper_strategies([official.row, threshold.row], strategy_ids=["official_80", "threshold_75"], current_ts_ms=1_012_000)
    by_id = {row["strategy_id"]: row for row in strategies}
    assert by_id["official_80"]["total_count"] == 1
    assert by_id["threshold_75"]["total_count"] == 1
    assert round(by_id["official_80"]["live_edge_cents"] or 0, 6) == 0.05
    assert round(by_id["threshold_75"]["live_edge_cents"] or 0, 6) == -0.03
    assert by_id["official_80"]["win_rate_plus_05c"] == 1.0
    assert by_id["threshold_75"]["win_rate_plus_05c"] == 0.0
    assert by_id["official_80"]["current_positions"][0]["live_edge"] == official.row.final_exit_edge_cents


def test_zero_signal_strategy_summary_is_readable() -> None:
    from pm_sports.research.crypto_5m.paper import summarize_paper_strategies

    strategies = summarize_paper_strategies([], strategy_ids=["official_80", "threshold_75"])
    assert [row["strategy_id"] for row in strategies] == ["official_80", "threshold_75"]
    assert strategies[0]["display_name"] == "Official 80"
    assert strategies[0]["total_count"] == 0
    assert strategies[0]["win_rate_plus_05c"] is None


def test_fixed_100_capital_contracts_and_live_paper_pnl() -> None:
    tracker = ForwardPaperTracker(sig(ask=0.25, ask_size=1_000), signal_snapshot=snap(1_010_000, 0.25, down_ask=0.25), valid_k=True, fill_mode="top_of_book_required")
    tracker.update(snap(1_015_000, 0.30, down_ask=0.31))
    assert tracker.row.capital_allocated == 100.0
    assert tracker.row.contracts == 400.0
    assert tracker.row.current_value == 120.0
    assert tracker.row.live_paper_pnl == 20.0
    assert tracker.row.live_paper_return_pct == 20.0


def test_final_paper_pnl_uses_final_bid_value() -> None:
    tracker = ForwardPaperTracker(sig(ask=0.20, ask_size=1_000), signal_snapshot=snap(1_010_000, 0.20, down_ask=0.20), valid_k=True, window_end_ts=1016)
    tracker.update(snap(1_016_000, 0.24, down_ask=0.25))
    assert tracker.row.closed is True
    assert tracker.row.final_value == 120.0
    assert tracker.row.final_paper_pnl == 20.0
    assert tracker.row.final_paper_return_pct == 20.0


def test_top_ask_size_insufficient_marks_unclean() -> None:
    tracker = ForwardPaperTracker(sig(ask=0.25), signal_snapshot=snap(1_010_000, 0.25, down_ask=0.25), valid_k=True)
    assert tracker.row.fillable_notional_at_top == 2.5
    assert tracker.row.fill_status == "insufficient_top_ask_size"
    assert tracker.row.clean_data is False
    assert "insufficient_top_ask_size" in tracker.row.clean_reasons


def test_strategy_summary_aggregates_dollar_pnl_by_signal_type() -> None:
    official = ForwardPaperTracker(sig(signal_id="official", ask=0.25, ask_size=1_000), signal_snapshot=snap(1_010_000, 0.25, down_ask=0.25), signal_type="official_80", valid_k=True)
    official.update(snap(1_011_000, 0.30, down_ask=0.31))
    threshold = ForwardPaperTracker(sig(signal_id="threshold", ask=0.20, ask_size=1_000), signal_snapshot=snap(1_010_000, 0.20, down_ask=0.20), signal_type="threshold_75", valid_k=True, window_end_ts=1011)
    threshold.update(snap(1_011_000, 0.18, down_ask=0.19))

    from pm_sports.research.crypto_5m.paper import summarize_paper_strategies

    by_id = {row["strategy_id"]: row for row in summarize_paper_strategies([official.row, threshold.row], strategy_ids=["official_80", "threshold_75"])}
    assert by_id["official_80"]["total_live_paper_pnl"] == 20.0
    assert by_id["official_80"]["total_best_paper_pnl"] == 20.0
    assert by_id["threshold_75"]["total_final_paper_pnl"] == -10.0
    assert by_id["threshold_75"]["avg_final_return_pct"] == -10.0


def test_default_paper_strategies_include_all_thresholds() -> None:
    from pm_sports.research.crypto_5m.paper import DEFAULT_PAPER_STRATEGIES

    assert DEFAULT_PAPER_STRATEGIES == ("official_80", "threshold_70", "threshold_75", "threshold_80", "threshold_85", "threshold_90")


def test_default_exit_policies_include_requested_forward_exits() -> None:
    assert DEFAULT_PAPER_EXIT_POLICIES == (
        "tp_plus_03c",
        "tp_plus_05c",
        "tp_plus_10c",
        "target_030",
        "target_035",
        "target_040",
        "normalize_dynamic_balanced",
        "normalize_dynamic_conservative",
        "normalize_dynamic_aggressive",
    )


def test_exit_policy_tp_plus_05c_closes_at_first_valid_bid() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="tp_plus_05c",
        signal_snapshot=snap(1_010_000, 0.24),
        valid_k=True,
    )
    tracker.update(snap(1_014_000, 0.28))
    assert tracker.row.closed is False
    tracker.update(snap(1_016_000, 0.29))
    assert tracker.row.closed is True
    assert tracker.row.exit_bid == 0.29
    assert tracker.row.exit_reason == "tp_plus_05c"
    assert tracker.row.time_to_exit_seconds == 6.0
    assert round(tracker.row.realized_sim_pnl or 0, 6) == round((100 / 0.24) * 0.29 - 100, 6)


def test_exit_policy_target_035_closes_at_first_bid_reaching_target() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="target_035",
        signal_snapshot=snap(1_010_000, 0.25),
        valid_k=True,
    )
    tracker.update(snap(1_014_000, 0.34))
    assert tracker.row.closed is False
    tracker.update(snap(1_019_000, 0.35))
    assert tracker.row.closed is True
    assert tracker.row.exit_bid == 0.35
    assert tracker.row.exit_reason == "target_035"
    assert tracker.row.time_to_exit_seconds == 9.0


def test_dynamic_normalization_does_not_close_just_because_time_passed() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="normalize_dynamic_balanced",
        signal_snapshot=snap(1_010_000, 0.22),
        valid_k=True,
        window_end_ts=1300,
    )
    tracker.update(snap(1_190_000, 0.24))
    assert tracker.row.closed is False
    assert tracker.row.exit_status == "open"
    assert tracker.row.normalization_hit is False
    assert tracker.row.realized_sim_pnl is None


def test_unclosed_dynamic_position_mark_to_market_varies_until_normalized() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="normalize_dynamic_balanced",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1300,
    )
    first_mtm = tracker.row.live_mark_to_market_pnl
    tracker.update(snap(1_020_000, 0.22))
    second_mtm = tracker.row.live_mark_to_market_pnl
    tracker.update(snap(1_030_000, 0.18))
    third_mtm = tracker.row.live_mark_to_market_pnl
    assert tracker.row.closed is False
    assert tracker.row.exit_status == "open"
    assert first_mtm != second_mtm
    assert second_mtm != third_mtm
    assert tracker.row.realized_sim_pnl is None


def test_dynamic_normalization_balanced_closes_only_when_bid_reaches_dynamic_target() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="normalize_dynamic_balanced",
        signal_snapshot=snap(1_010_000, 0.22),
        valid_k=True,
        window_end_ts=1300,
    )
    assert tracker.row.dynamic_target_bid == 0.35
    tracker.update(snap(1_069_000, 0.32))
    assert tracker.row.closed is False
    assert tracker.row.dynamic_target_bid == 0.33
    tracker.update(snap(1_070_000, 0.33))
    assert tracker.row.closed is True
    assert tracker.row.normalization_hit is True
    assert tracker.row.exit_status == "normalized"
    assert tracker.row.exit_reason == "normalize_dynamic_balanced"
    assert tracker.row.exit_bid == 0.33


def test_dynamic_normalization_target_changes_with_seconds_to_end() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="normalize_dynamic_balanced",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1300,
    )
    assert tracker.row.dynamic_target_bid == 0.35
    assert ">=240s" in (tracker.row.dynamic_target_label or "")
    tracker.update(snap(1_070_000, 0.20))
    assert tracker.row.dynamic_target_bid == 0.33
    assert "180-240s" in (tracker.row.dynamic_target_label or "")
    tracker.update(snap(1_181_000, 0.20))
    assert tracker.row.dynamic_target_bid == 0.28
    assert "60-120s" in (tracker.row.dynamic_target_label or "")


def test_closed_exit_policy_row_does_not_change_with_later_snapshots() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="tp_plus_05c",
        signal_snapshot=snap(1_010_000, 0.24),
        valid_k=True,
    )
    tracker.update(snap(1_016_000, 0.29))
    first_exit_ts = tracker.row.exit_ts_ms
    first_pnl = tracker.row.realized_sim_pnl
    tracker.update(snap(1_020_000, 0.50))
    assert tracker.row.exit_ts_ms == first_exit_ts
    assert tracker.row.exit_bid == 0.29
    assert tracker.row.realized_sim_pnl == first_pnl
    assert tracker.row.max_exit_bid_after_entry == 0.29


def test_no_normalization_before_window_end_is_miss_not_fallback_close() -> None:
    tracker = PaperExitTradeTracker(
        sig(ask=0.24, ask_size=1_000),
        exit_policy="tp_plus_10c",
        signal_snapshot=snap(1_010_000, 0.22),
        valid_k=True,
        window_end_ts=1070,
    )
    tracker.update(snap(1_069_000, 0.25))
    assert tracker.row.closed is False
    tracker.update(snap(1_070_000, 0.26))
    assert tracker.row.closed is False
    assert tracker.row.exit_status == "no_normalization_before_window_end"
    assert tracker.row.no_exit_reason == "no_normalization_before_window_end"
    assert tracker.row.normalization_hit is False
    assert tracker.row.exit_bid is None
    assert tracker.row.realized_sim_pnl is None
    assert tracker.row.expired is True
    assert tracker.row.live_mark_to_market_pnl is not None


def test_exit_policy_insufficient_top_ask_size_is_unclean_and_not_realized() -> None:
    tracker = PaperExitTradeTracker(sig(ask=0.25, ask_size=10), exit_policy="tp_plus_03c", signal_snapshot=snap(1_010_000, 0.25, down_ask=0.25), valid_k=True)
    assert tracker.row.fillable_notional_at_top == 2.5
    assert tracker.row.fill_status == "insufficient_top_ask_size"
    assert tracker.row.contracts is None
    assert tracker.row.clean_data is False
    tracker.update(snap(1_011_000, 0.29, down_ask=0.30))
    assert tracker.row.closed is False
    assert tracker.row.exit_status == "not_filled"
    assert tracker.row.no_exit_reason == "insufficient_top_ask_size"
    assert tracker.row.exit_reason is None
    assert tracker.row.realized_sim_pnl is None
    assert tracker.row.live_mark_to_market_pnl is None


def test_exit_summary_separates_all_vs_clean_sample() -> None:
    clean_win = PaperExitTradeTracker(sig(signal_id="clean", ask=0.20, ask_size=1_000), exit_policy="tp_plus_05c", signal_snapshot=snap(1_010_000, 0.20), valid_k=True)
    clean_win.update(snap(1_011_000, 0.25))
    dirty_win = PaperExitTradeTracker(sig(signal_id="dirty", ask=0.20, ask_size=10), exit_policy="tp_plus_05c", signal_snapshot=snap(1_010_000, 0.20), valid_k=True)
    dirty_win.update(snap(1_011_000, 0.25))
    summary = summarize_paper_exit_rows([clean_win.row, dirty_win.row])
    assert summary["overall"]["trades_count"] == 2
    assert summary["overall"]["attempts_count"] == 2
    assert summary["overall"]["filled_positions"] == 1
    assert summary["overall"]["rejected_attempts"] == 1
    assert summary["overall"]["closed_trades"] == 1
    assert summary["overall"]["normalized_trades"] == 1
    assert summary["overall"]["no_exit_trades"] == 0
    assert summary["overall"]["hit_rate"] == 1.0
    assert summary["overall"]["filled_trades"] == 1
    assert summary["overall"]["clean_trades"] == 1
    assert summary["overall"]["win_rate"] == 1.0
    assert summary["overall"]["win_rate_clean"] == 1.0
    assert summary["overall"]["sim_win_rate"] == 1.0
    assert summary["overall"]["total_final_sim_pnl"] is not None
    assert summary["overall"]["insufficient_top_ask_size_trades"] == 1


def test_no_exit_counts_as_hit_rate_miss_but_not_closed_wr_loss() -> None:
    normalized = PaperExitTradeTracker(
        sig(signal_id="hit", ask=0.20, ask_size=1_000),
        exit_policy="tp_plus_05c",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1300,
    )
    normalized.update(snap(1_011_000, 0.25))
    no_exit = PaperExitTradeTracker(
        sig(signal_id="miss", ask=0.20, ask_size=1_000),
        exit_policy="tp_plus_05c",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1011,
    )
    no_exit.update(snap(1_011_000, 0.21))
    summary = summarize_paper_exit_rows([normalized.row, no_exit.row])
    assert summary["overall"]["trades_count"] == 2
    assert summary["overall"]["normalized_trades"] == 1
    assert summary["overall"]["no_exit_trades"] == 1
    assert summary["overall"]["hit_rate"] == 0.5
    assert summary["overall"]["win_rate"] == 1.0
    assert summary["overall"]["closed_trades"] == 1
    assert summary["overall"]["total_live_mark_to_market_pnl"] is not None
    assert summary["overall"]["total_no_exit_mark_to_market_pnl"] is not None
    assert summary["overall"]["total_final_sim_pnl"] == round((100 / 0.20) * 0.25 - 100, 2) + round((100 / 0.20) * 0.21 - 100, 2)


def test_final_sim_pnl_uses_realized_for_closed_and_current_bid_for_open_positions() -> None:
    closed = PaperExitTradeTracker(
        sig(signal_id="closed", ask=0.20, ask_size=1_000),
        exit_policy="tp_plus_05c",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1300,
    )
    closed.update(snap(1_011_000, 0.25))
    open_trade = PaperExitTradeTracker(
        sig(signal_id="open", ask=0.25, ask_size=1_000),
        exit_policy="tp_plus_10c",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1300,
    )
    open_trade.update(snap(1_020_000, 0.22))
    rejected = PaperExitTradeTracker(
        sig(signal_id="rejected", ask=0.20, ask_size=10),
        exit_policy="tp_plus_03c",
        signal_snapshot=snap(1_010_000, 0.20),
        valid_k=True,
        window_end_ts=1300,
    )
    rejected.update(snap(1_020_000, 0.30))
    summary = summarize_paper_exit_rows([closed.row, open_trade.row, rejected.row])
    expected_closed = round((100 / 0.20) * 0.25 - 100, 2)
    expected_open = round((100 / 0.25) * 0.22 - 100, 2)
    assert summary["overall"]["filled_positions"] == 2
    assert summary["overall"]["rejected_attempts"] == 1
    assert summary["overall"]["total_final_sim_pnl"] == expected_closed + expected_open
    assert summary["overall"]["sim_win_rate"] == 0.5


def test_strategy_exit_summary_matrix_groups_by_signal_and_policy() -> None:
    official = PaperExitTradeTracker(sig(signal_id="official", ask=0.20, ask_size=1_000), exit_policy="tp_plus_03c", signal_snapshot=snap(1_010_000, 0.20), signal_type="official_80", valid_k=True)
    official.update(snap(1_011_000, 0.23))
    threshold = PaperExitTradeTracker(sig(signal_id="threshold", ask=0.20, ask_size=1_000), exit_policy="target_035", signal_snapshot=snap(1_010_000, 0.20), signal_type="threshold_75", valid_k=True)
    threshold.update(snap(1_011_000, 0.36))
    rows = summarize_paper_exit_strategies(
        [official.row, threshold.row],
        strategy_ids=["official_80", "threshold_75"],
        exit_policies=["tp_plus_03c", "target_035"],
    )
    by_key = {(row["strategy_id"], row["exit_policy"]): row for row in rows}
    assert by_key[("official_80", "tp_plus_03c")]["closed_trades"] == 1
    assert by_key[("threshold_75", "target_035")]["closed_trades"] == 1
    assert by_key[("threshold_75", "target_035")]["win_rate"] == 1.0
    assert by_key[("official_80", "target_035")]["total_trades"] == 0


def test_rebuild_exit_trades_from_snapshots_and_uses_ask_to_bid_pnl() -> None:
    rows = rebuild_paper_exit_trades_from_snapshots(
        [sig(ask=0.24, bid=0.18, ask_size=1_000)],
        [snap(1_010_000, 0.18), snap(1_014_000, 0.23), snap(1_016_000, 0.29)],
        exit_policies=["tp_plus_05c"],
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.entry_ask == 0.24
    assert row.entry_bid == 0.18
    assert row.exit_bid == 0.29
    assert row.exit_reason == "tp_plus_05c"
    assert row.realized_sim_pnl and row.realized_sim_pnl > 0


def test_bid_to_bid_is_not_used_for_exit_policy_pnl_or_trigger() -> None:
    tracker = PaperExitTradeTracker(
        sig(bid=0.18, ask=0.24, ask_size=1_000),
        exit_policy="tp_plus_05c",
        signal_snapshot=snap(1_010_000, 0.18),
        valid_k=True,
    )
    tracker.update(snap(1_020_000, 0.23))  # +5c vs entry bid, still below ask + 5c.
    assert tracker.row.closed is False
    assert tracker.row.realized_sim_pnl is None
    tracker.update(snap(1_021_000, 0.29))
    assert tracker.row.closed is True
    assert tracker.row.exit_bid == 0.29


def test_create_exit_policy_trackers_opens_one_row_per_policy() -> None:
    trackers = create_paper_exit_trackers_for_signal(
        sig(ask=0.24, ask_size=1_000),
        exit_policies=["tp_plus_03c", "normalize_dynamic_balanced"],
        signal_snapshot=snap(1_010_000, 0.22),
        valid_k=True,
    )
    assert [tracker.row.exit_policy for tracker in trackers] == ["tp_plus_03c", "normalize_dynamic_balanced"]
    assert all(tracker.row.entry_ask == 0.24 for tracker in trackers)
