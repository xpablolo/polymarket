"""Forward paper markout tracking for BTC 5m overreaction research.

Research-only: this module simulates follow-signal markouts from public observed
books. It has no wallet, auth, signing, order, broker, execution, or real trading.
Entries are marked at the underdog ASK observed at signal time; exits/markouts
are future underdog BID observations, with fixed-dollar simulated paper PnL diagnostics.
"""
from __future__ import annotations

import csv
import json
import statistics
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Iterable

from pm_sports.research.crypto_5m.schemas import MarketSnapshot, OverreactionSignal

PLUS_TARGETS: tuple[tuple[str, float], ...] = (("03c", 0.03), ("05c", 0.05), ("10c", 0.10))
BID_TARGETS: tuple[tuple[str, float], ...] = (("030", 0.30), ("035", 0.35), ("040", 0.40), ("045", 0.45), ("050", 0.50))
DEFAULT_PAPER_STRATEGIES: tuple[str, ...] = ("official_80", "threshold_70", "threshold_75", "threshold_80", "threshold_85", "threshold_90")
DEFAULT_PAPER_EXIT_POLICIES: tuple[str, ...] = (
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
DEFAULT_PAPER_CAPITAL_PER_SIGNAL = 100.0
DEFAULT_PAPER_FILL_MODE = "top_of_book_required"
NO_NORMALIZATION_STATUS = "no_normalization_before_window_end"
DYNAMIC_NORMALIZATION_RULES: dict[str, tuple[tuple[float, float, float, str], ...]] = {
    "normalize_dynamic_conservative": (
        (240.0, 0.10, 0.40, ">=240s:max(entry+0.10,0.40)"),
        (180.0, 0.08, 0.38, "180-240s:max(entry+0.08,0.38)"),
        (120.0, 0.06, 0.35, "120-180s:max(entry+0.06,0.35)"),
        (60.0, 0.05, 0.33, "60-120s:max(entry+0.05,0.33)"),
    ),
    "normalize_dynamic_balanced": (
        (240.0, 0.08, 0.35, ">=240s:max(entry+0.08,0.35)"),
        (180.0, 0.06, 0.33, "180-240s:max(entry+0.06,0.33)"),
        (120.0, 0.05, 0.30, "120-180s:max(entry+0.05,0.30)"),
        (60.0, 0.03, 0.28, "60-120s:max(entry+0.03,0.28)"),
    ),
    "normalize_dynamic_aggressive": (
        (240.0, 0.05, 0.30, ">=240s:max(entry+0.05,0.30)"),
        (180.0, 0.04, 0.29, "180-240s:max(entry+0.04,0.29)"),
        (120.0, 0.03, 0.28, "120-180s:max(entry+0.03,0.28)"),
        (60.0, 0.02, 0.27, "60-120s:max(entry+0.02,0.27)"),
    ),
}


@dataclass(frozen=True, slots=True)
class ExitPolicySpec:
    policy_id: str
    kind: str
    display_name: str
    delta: float | None = None
    target_bid: float | None = None
    seconds: float | None = None
    preclose_seconds: float | None = None
    dynamic_profile: str | None = None


def exit_policy_specs(policy_ids: Iterable[str] | None = None) -> list[ExitPolicySpec]:
    return [exit_policy_spec(policy_id) for policy_id in (policy_ids or DEFAULT_PAPER_EXIT_POLICIES)]


def exit_policy_spec(policy_id: str) -> ExitPolicySpec:
    specs = {
        "tp_plus_03c": ExitPolicySpec("tp_plus_03c", "take_profit_delta", "TP +3c", delta=0.03),
        "tp_plus_05c": ExitPolicySpec("tp_plus_05c", "take_profit_delta", "TP +5c", delta=0.05),
        "tp_plus_10c": ExitPolicySpec("tp_plus_10c", "take_profit_delta", "TP +10c", delta=0.10),
        "target_030": ExitPolicySpec("target_030", "target_bid", "Target 0.30", target_bid=0.30),
        "target_035": ExitPolicySpec("target_035", "target_bid", "Target 0.35", target_bid=0.35),
        "target_040": ExitPolicySpec("target_040", "target_bid", "Target 0.40", target_bid=0.40),
        "normalize_dynamic_balanced": ExitPolicySpec("normalize_dynamic_balanced", "dynamic_normalization", "Dynamic Balanced", dynamic_profile="normalize_dynamic_balanced"),
        "normalize_dynamic_conservative": ExitPolicySpec("normalize_dynamic_conservative", "dynamic_normalization", "Dynamic Conservative", dynamic_profile="normalize_dynamic_conservative"),
        "normalize_dynamic_aggressive": ExitPolicySpec("normalize_dynamic_aggressive", "dynamic_normalization", "Dynamic Aggressive", dynamic_profile="normalize_dynamic_aggressive"),
        # Legacy research policies remain parseable for old replay artifacts but
        # are intentionally not active defaults: the current hypothesis exits
        # only when price normalizes.
        "time_60s": ExitPolicySpec("time_60s", "time_exit", "Time 60s", seconds=60.0),
        "time_120s": ExitPolicySpec("time_120s", "time_exit", "Time 120s", seconds=120.0),
        "time_180s": ExitPolicySpec("time_180s", "time_exit", "Time 180s", seconds=180.0),
        "preclose_30s": ExitPolicySpec("preclose_30s", "preclose", "Pre-close 30s", preclose_seconds=30.0),
    }
    try:
        return specs[policy_id]
    except KeyError as exc:
        raise ValueError(f"unknown paper exit policy: {policy_id}") from exc



@dataclass(slots=True)
class ForwardPaperSignalRow:
    signal_id: str
    signal_type: str
    source_type: str
    threshold_bucket: str | None
    market_slug: str
    condition_id: str
    favored_outcome: str
    underdog_outcome: str
    underdog_token_id: str
    signal_ts_ms: int
    seconds_from_start: float
    time_remaining_seconds: float
    entry_ask: float | None
    entry_bid: float | None
    spread_at_entry: float | None
    top_ask_size_at_entry: float | None
    capital_allocated: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL
    fill_status: str = "unknown"
    fillable_notional_at_top: float | None = None
    contracts: float | None = None
    current_value: float | None = None
    live_paper_pnl: float | None = None
    live_paper_return_pct: float | None = None
    max_value: float | None = None
    max_paper_pnl: float | None = None
    max_paper_return_pct: float | None = None
    worst_value: float | None = None
    worst_paper_pnl: float | None = None
    worst_paper_return_pct: float | None = None
    final_value: float | None = None
    final_paper_pnl: float | None = None
    final_paper_return_pct: float | None = None
    k_status: str = "unknown"
    valid_k: bool = False
    k_price: float | None = None
    btc_distance_bps: float | None = None
    clean_data: bool = False
    clean_reasons: list[str] = field(default_factory=list)
    max_exit_bid_after_entry: float | None = None
    worst_exit_bid_after_entry: float | None = None
    final_exit_bid_before_close: float | None = None
    best_exit_edge_cents: float | None = None
    final_exit_edge_cents: float | None = None
    hit_plus_03c: bool = False
    hit_plus_05c: bool = False
    hit_plus_10c: bool = False
    hit_030: bool = False
    hit_035: bool = False
    hit_040: bool = False
    hit_045: bool = False
    hit_050: bool = False
    seconds_to_plus_03c: float | None = None
    seconds_to_plus_05c: float | None = None
    seconds_to_plus_10c: float | None = None
    seconds_to_030: float | None = None
    seconds_to_035: float | None = None
    seconds_to_040: float | None = None
    seconds_to_045: float | None = None
    seconds_to_050: float | None = None
    expired: bool = False
    closed: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ForwardPaperTracker:
    """Track one simulated follow-signal markout from entry ASK to future BID."""

    def __init__(
        self,
        signal: OverreactionSignal,
        *,
        signal_snapshot: MarketSnapshot | None = None,
        k_status: str | None = None,
        valid_k: bool | None = None,
        signal_type: str = "official_80",
        source_type: str | None = None,
        threshold_bucket: str | int | float | None = None,
        window_end_ts: int | None = None,
        capital_per_signal: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL,
        fill_mode: str = DEFAULT_PAPER_FILL_MODE,
    ) -> None:
        self.window_end_ms = window_end_ts * 1000 if window_end_ts is not None else None
        reasons = clean_reasons_for_signal(signal, signal_snapshot=signal_snapshot, k_status=k_status, valid_k=valid_k)
        status = k_status or (signal_snapshot.price_to_beat_status if signal_snapshot is not None else "unknown")
        is_valid_k = bool(valid_k) if valid_k is not None else status == "valid_k"
        self.row = ForwardPaperSignalRow(
            signal_id=signal.signal_id,
            signal_type=signal_type,
            source_type=source_type or signal_type,
            threshold_bucket=str(threshold_bucket) if threshold_bucket is not None else None,
            market_slug=signal.market_slug,
            condition_id=signal.condition_id,
            favored_outcome=signal.favored_outcome,
            underdog_outcome=signal.underdog_outcome,
            underdog_token_id=signal.underdog_token_id,
            signal_ts_ms=signal.signal_ts_ms,
            seconds_from_start=signal.seconds_from_start,
            time_remaining_seconds=signal.time_remaining_seconds,
            entry_ask=signal.underdog_ask,
            entry_bid=signal.underdog_bid,
            spread_at_entry=signal.underdog_spread,
            top_ask_size_at_entry=signal.underdog_top_ask_size,
            capital_allocated=float(capital_per_signal),
            k_status=status,
            valid_k=is_valid_k,
            k_price=signal.k_price,
            btc_distance_bps=signal.btc_distance_bps,
            clean_data=not reasons,
            clean_reasons=reasons,
            warnings=list(signal.warnings),
        )
        self.fill_mode = fill_mode
        self._initialize_fill_state()
        # Include the signal snapshot bid as the first observable future mark if it is
        # at/after the signal timestamp. Entry edge still uses ASK, never BID.
        if signal_snapshot is not None and signal_snapshot.ts_ms >= signal.signal_ts_ms:
            self.update(signal_snapshot)

    def _initialize_fill_state(self) -> None:
        row = self.row
        entry = row.entry_ask
        capital = float(row.capital_allocated)
        top_size = row.top_ask_size_at_entry
        row.fillable_notional_at_top = _money(entry * top_size) if entry is not None and top_size is not None else None
        if entry is None:
            row.fill_status = "missing_entry_ask"
            row.clean_data = False
            if "missing_entry_ask" not in row.clean_reasons:
                row.clean_reasons.append("missing_entry_ask")
            return
        if entry <= 0:
            row.fill_status = "invalid_entry_ask"
            row.clean_data = False
            if "invalid_entry_ask" not in row.clean_reasons:
                row.clean_reasons.append("invalid_entry_ask")
            return
        row.contracts = _money(capital / entry)
        if self.fill_mode == "top_of_book_required":
            if row.fillable_notional_at_top is not None and row.fillable_notional_at_top + 1e-9 < capital:
                row.fill_status = "insufficient_top_ask_size"
                row.clean_data = False
                if "insufficient_top_ask_size" not in row.clean_reasons:
                    row.clean_reasons.append("insufficient_top_ask_size")
                return
            if top_size is None:
                row.fill_status = "unknown_top_ask_size"
                row.clean_data = False
                if "unknown_top_ask_size" not in row.clean_reasons:
                    row.clean_reasons.append("unknown_top_ask_size")
                return
        row.fill_status = "filled"

    def update(self, snapshot: MarketSnapshot) -> ForwardPaperSignalRow:
        if snapshot.market_slug != self.row.market_slug or snapshot.ts_ms < self.row.signal_ts_ms:
            return self.row
        book = snapshot.up if self.row.underdog_outcome == "Up" else snapshot.down
        bid = book.best_bid
        if bid is None:
            warning = f"missing underdog bid at {snapshot.ts_ms}"
            if warning not in self.row.warnings:
                self.row.warnings.append(warning)
            return self.row
        elapsed_s = max(0.0, (snapshot.ts_ms - self.row.signal_ts_ms) / 1000.0)
        self.row.max_exit_bid_after_entry = _max_optional(self.row.max_exit_bid_after_entry, bid)
        self.row.worst_exit_bid_after_entry = _min_optional(self.row.worst_exit_bid_after_entry, bid)
        self.row.final_exit_bid_before_close = bid
        if self.row.fill_status == "filled":
            self._refresh_paper_values(current_bid=bid)
        if self.window_end_ms is not None and snapshot.ts_ms >= self.window_end_ms:
            self.row.expired = True
            self.row.closed = True
        self._refresh_edges_and_hits(bid, elapsed_s)
        return self.row

    def _refresh_paper_values(self, *, current_bid: float) -> None:
        row = self.row
        contracts = row.contracts
        capital = row.capital_allocated
        if contracts is None or capital <= 0:
            return
        row.current_value = _money(contracts * current_bid)
        row.live_paper_pnl = _money(row.current_value - capital)
        row.live_paper_return_pct = _pct(row.live_paper_pnl, capital)
        if row.max_exit_bid_after_entry is not None:
            row.max_value = _money(contracts * row.max_exit_bid_after_entry)
            row.max_paper_pnl = _money(row.max_value - capital)
            row.max_paper_return_pct = _pct(row.max_paper_pnl, capital)
        if row.worst_exit_bid_after_entry is not None:
            row.worst_value = _money(contracts * row.worst_exit_bid_after_entry)
            row.worst_paper_pnl = _money(row.worst_value - capital)
            row.worst_paper_return_pct = _pct(row.worst_paper_pnl, capital)
        if row.final_exit_bid_before_close is not None:
            row.final_value = _money(contracts * row.final_exit_bid_before_close)
            row.final_paper_pnl = _money(row.final_value - capital)
            row.final_paper_return_pct = _pct(row.final_paper_pnl, capital)

    def _refresh_edges_and_hits(self, bid: float, elapsed_s: float) -> None:
        entry = self.row.entry_ask
        if entry is None:
            if "missing_entry_ask" not in self.row.clean_reasons:
                self.row.clean_reasons.append("missing_entry_ask")
            self.row.clean_data = False
            return
        if self.row.max_exit_bid_after_entry is not None:
            self.row.best_exit_edge_cents = round(self.row.max_exit_bid_after_entry - entry, 10)
        if self.row.final_exit_bid_before_close is not None:
            self.row.final_exit_edge_cents = round(self.row.final_exit_bid_before_close - entry, 10)
        for suffix, delta in PLUS_TARGETS:
            if bid >= entry + delta:
                setattr(self.row, f"hit_plus_{suffix}", True)
                seconds_field = f"seconds_to_plus_{suffix}"
                if getattr(self.row, seconds_field) is None:
                    setattr(self.row, seconds_field, elapsed_s)
        for suffix, target in BID_TARGETS:
            if bid >= target:
                setattr(self.row, f"hit_{suffix}", True)
                seconds_field = f"seconds_to_{suffix}"
                if getattr(self.row, seconds_field) is None:
                    setattr(self.row, seconds_field, elapsed_s)


@dataclass(slots=True)
class PaperExitTradeRow:
    """One explicit simulated paper exit policy applied to one signal.

    Research-only: entry is always observed underdog ASK; exit is always future
    underdog BID. This is a behavioral forward paper diagnostic, not execution.
    """

    trade_id: str
    parent_signal_id: str
    signal_type: str
    source_type: str
    threshold_bucket: str | None
    exit_policy: str
    exit_policy_display: str
    market_slug: str
    condition_id: str
    favored_outcome: str
    underdog_outcome: str
    underdog_token_id: str
    signal_ts_ms: int
    entry_ts_ms: int
    seconds_from_start: float
    time_remaining_seconds: float
    entry_ask: float | None
    entry_bid: float | None
    spread_at_entry: float | None
    top_ask_size_at_entry: float | None
    capital_allocated: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL
    fill_status: str = "unknown"
    fillable_notional_at_top: float | None = None
    contracts: float | None = None
    current_bid: float | None = None
    current_value: float | None = None
    open_mark_to_market_pnl: float | None = None
    open_mark_to_market_return_pct: float | None = None
    live_mark_to_market_pnl: float | None = None
    live_mark_to_market_return_pct: float | None = None
    max_unrealized_pnl: float | None = None
    max_unrealized_return_pct: float | None = None
    worst_unrealized_pnl: float | None = None
    worst_unrealized_return_pct: float | None = None
    max_exit_bid_after_entry: float | None = None
    worst_exit_bid_after_entry: float | None = None
    last_observed_bid: float | None = None
    last_observed_ts_ms: int | None = None
    exit_bid: float | None = None
    exit_ts_ms: int | None = None
    exit_reason: str | None = None
    realized_sim_pnl: float | None = None
    realized_return_pct: float | None = None
    time_to_exit_seconds: float | None = None
    dynamic_target_bid: float | None = None
    dynamic_target_label: str | None = None
    normalization_hit: bool = False
    exit_status: str = "open"
    no_exit_reason: str | None = None
    k_status: str = "unknown"
    valid_k: bool = False
    k_price: float | None = None
    btc_distance_bps: float | None = None
    clean_data: bool = False
    clean_reasons: list[str] = field(default_factory=list)
    stale_feed: bool = False
    one_sided_book: bool = False
    expired: bool = False
    closed: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PaperExitTradeTracker:
    """Track one explicit simulated exit policy for one paper signal."""

    def __init__(
        self,
        signal: OverreactionSignal,
        *,
        exit_policy: str,
        signal_snapshot: MarketSnapshot | None = None,
        k_status: str | None = None,
        valid_k: bool | None = None,
        signal_type: str = "official_80",
        source_type: str | None = None,
        threshold_bucket: str | int | float | None = None,
        window_end_ts: int | None = None,
        capital_per_signal: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL,
        fill_mode: str = DEFAULT_PAPER_FILL_MODE,
    ) -> None:
        self.spec = exit_policy_spec(exit_policy)
        self.window_end_ms = window_end_ts * 1000 if window_end_ts is not None else None
        self.fill_mode = fill_mode
        reasons = clean_reasons_for_signal(signal, signal_snapshot=signal_snapshot, k_status=k_status, valid_k=valid_k)
        status = k_status or (signal_snapshot.price_to_beat_status if signal_snapshot is not None else "unknown")
        is_valid_k = bool(valid_k) if valid_k is not None else status == "valid_k"
        self.row = PaperExitTradeRow(
            trade_id=f"{signal.signal_id}:{self.spec.policy_id}",
            parent_signal_id=signal.signal_id,
            signal_type=signal_type,
            source_type=source_type or signal_type,
            threshold_bucket=str(threshold_bucket) if threshold_bucket is not None else None,
            exit_policy=self.spec.policy_id,
            exit_policy_display=self.spec.display_name,
            market_slug=signal.market_slug,
            condition_id=signal.condition_id,
            favored_outcome=signal.favored_outcome,
            underdog_outcome=signal.underdog_outcome,
            underdog_token_id=signal.underdog_token_id,
            signal_ts_ms=signal.signal_ts_ms,
            entry_ts_ms=signal.signal_ts_ms,
            seconds_from_start=signal.seconds_from_start,
            time_remaining_seconds=signal.time_remaining_seconds,
            entry_ask=signal.underdog_ask,
            entry_bid=signal.underdog_bid,
            spread_at_entry=signal.underdog_spread,
            top_ask_size_at_entry=signal.underdog_top_ask_size,
            capital_allocated=float(capital_per_signal),
            k_status=status,
            valid_k=is_valid_k,
            k_price=signal.k_price,
            btc_distance_bps=signal.btc_distance_bps,
            clean_data=not reasons,
            clean_reasons=reasons,
            stale_feed="stale_feed" in reasons,
            one_sided_book="one_sided_book" in reasons,
            warnings=list(signal.warnings),
        )
        self._initialize_fill_state()
        if signal_snapshot is not None and signal_snapshot.ts_ms >= signal.signal_ts_ms:
            self.update(signal_snapshot)

    def _initialize_fill_state(self) -> None:
        row = self.row
        entry = row.entry_ask
        capital = float(row.capital_allocated)
        top_size = row.top_ask_size_at_entry
        row.fillable_notional_at_top = _money(entry * top_size) if entry is not None and top_size is not None else None
        if entry is None:
            self._mark_unclean("missing_entry_ask")
            row.fill_status = "missing_entry_ask"
            row.exit_status = "not_filled"
            row.no_exit_reason = "missing_entry_ask"
            return
        if entry <= 0:
            self._mark_unclean("invalid_entry_ask")
            row.fill_status = "invalid_entry_ask"
            row.exit_status = "not_filled"
            row.no_exit_reason = "invalid_entry_ask"
            return
        if self.fill_mode == "top_of_book_required":
            if row.fillable_notional_at_top is not None and row.fillable_notional_at_top + 1e-9 < capital:
                self._mark_unclean("insufficient_top_ask_size")
                row.fill_status = "insufficient_top_ask_size"
                row.exit_status = "not_filled"
                row.no_exit_reason = "insufficient_top_ask_size"
                return
            if top_size is None:
                self._mark_unclean("unknown_top_ask_size")
                row.fill_status = "unknown_top_ask_size"
                row.exit_status = "not_filled"
                row.no_exit_reason = "unknown_top_ask_size"
                return
        row.contracts = _money(capital / entry)
        row.fill_status = "filled"

    def update(self, snapshot: MarketSnapshot) -> PaperExitTradeRow:
        if self.row.closed or self.row.exit_status == NO_NORMALIZATION_STATUS:
            return self.row
        if snapshot.market_slug != self.row.market_slug or snapshot.ts_ms < self.row.signal_ts_ms:
            return self.row
        book = snapshot.up if self.row.underdog_outcome == "Up" else snapshot.down
        bid = book.best_bid
        if bid is None:
            warning = f"missing underdog bid at {snapshot.ts_ms}"
            if warning not in self.row.warnings:
                self.row.warnings.append(warning)
            self._mark_unclean("one_sided_book")
            self.row.one_sided_book = True
            return self.row
        elapsed_s = max(0.0, (snapshot.ts_ms - self.row.signal_ts_ms) / 1000.0)
        self.row.current_bid = bid
        self.row.last_observed_bid = bid
        self.row.last_observed_ts_ms = snapshot.ts_ms
        self.row.max_exit_bid_after_entry = _max_optional(self.row.max_exit_bid_after_entry, bid)
        self.row.worst_exit_bid_after_entry = _min_optional(self.row.worst_exit_bid_after_entry, bid)
        if _snapshot_has_stale_feed(snapshot):
            self._mark_unclean("stale_feed")
            self.row.stale_feed = True
        if self.row.fill_status != "filled":
            # No simulated position exists unless the full $100 can be filled at
            # the observed top ask. Keep diagnostic bid/target tracking, but do
            # not create fake contracts, exits, or PnL for an unfilled attempt.
            target, label = self._current_target(snapshot)
            self.row.dynamic_target_bid = target
            self.row.dynamic_target_label = label
            return self.row
        self._refresh_unrealized_values(current_bid=bid)
        reason = self._exit_reason(snapshot=snapshot, bid=float(bid), elapsed_s=elapsed_s)
        if reason is not None:
            self._close(snapshot=snapshot, bid=float(bid), reason=reason)
        elif self.window_end_ms is not None and snapshot.ts_ms >= self.window_end_ms:
            self._mark_no_normalization()
        return self.row

    def _exit_reason(self, *, snapshot: MarketSnapshot, bid: float, elapsed_s: float) -> str | None:
        entry = self.row.entry_ask
        target, label = self._current_target(snapshot)
        self.row.dynamic_target_bid = target
        self.row.dynamic_target_label = label
        if target is not None and bid + 1e-12 >= target:
            return self.spec.policy_id
        # Legacy research policies stay available for replay/custom analysis,
        # but current defaults do not include them.
        if self.spec.kind == "time_exit" and self.spec.seconds is not None and elapsed_s >= self.spec.seconds:
            return self.spec.policy_id
        if self.spec.kind == "preclose" and self.spec.preclose_seconds is not None and self.window_end_ms is not None:
            seconds_to_end = (self.window_end_ms - snapshot.ts_ms) / 1000.0
            if seconds_to_end <= self.spec.preclose_seconds:
                return self.spec.policy_id
        return None

    def _current_target(self, snapshot: MarketSnapshot) -> tuple[float | None, str | None]:
        entry = self.row.entry_ask
        if entry is None:
            return None, "missing_entry_ask"
        if self.spec.kind == "take_profit_delta" and self.spec.delta is not None:
            target = min(1.0, entry + self.spec.delta)
            return round(target, 10), f"fixed:entry+{self.spec.delta:.2f}"
        if self.spec.kind == "target_bid" and self.spec.target_bid is not None:
            return self.spec.target_bid, f"fixed:{self.spec.target_bid:.2f}"
        if self.spec.kind != "dynamic_normalization" or self.spec.dynamic_profile is None:
            return None, self.spec.kind
        if self.window_end_ms is None:
            return None, "dynamic:no_window_end"
        seconds_to_end = (self.window_end_ms - snapshot.ts_ms) / 1000.0
        if seconds_to_end < 60.0:
            return None, "<60s:no_new_target"
        for min_seconds_left, delta, absolute, label in DYNAMIC_NORMALIZATION_RULES[self.spec.dynamic_profile]:
            if seconds_to_end >= min_seconds_left:
                target = min(1.0, max(entry + delta, absolute))
                return round(target, 10), label
        return None, "<60s:no_new_target"

    def _refresh_unrealized_values(self, *, current_bid: float) -> None:
        row = self.row
        contracts = row.contracts
        capital = row.capital_allocated
        if contracts is None or capital <= 0:
            return
        row.current_value = _money(contracts * current_bid)
        row.open_mark_to_market_pnl = _money(row.current_value - capital)
        row.open_mark_to_market_return_pct = _pct(row.open_mark_to_market_pnl, capital)
        # Canonical live/unrealized mark. The older open_* fields are kept for
        # compatibility, but no-exit rows also need their mark preserved because
        # they did not realize an exit.
        row.live_mark_to_market_pnl = row.open_mark_to_market_pnl
        row.live_mark_to_market_return_pct = row.open_mark_to_market_return_pct
        if row.max_exit_bid_after_entry is not None:
            max_value = _money(contracts * row.max_exit_bid_after_entry)
            row.max_unrealized_pnl = _money((max_value or 0.0) - capital)
            row.max_unrealized_return_pct = _pct(row.max_unrealized_pnl, capital)
        if row.worst_exit_bid_after_entry is not None:
            worst_value = _money(contracts * row.worst_exit_bid_after_entry)
            row.worst_unrealized_pnl = _money((worst_value or 0.0) - capital)
            row.worst_unrealized_return_pct = _pct(row.worst_unrealized_pnl, capital)

    def _close(self, *, snapshot: MarketSnapshot, bid: float, reason: str) -> None:
        if self.row.closed:
            return
        self.row.closed = True
        self.row.expired = bool(self.window_end_ms is not None and snapshot.ts_ms >= self.window_end_ms)
        self.row.normalization_hit = self.spec.kind not in {"time_exit", "preclose"}
        self.row.exit_status = "normalized" if self.row.normalization_hit else reason
        self.row.exit_bid = bid
        self.row.exit_ts_ms = snapshot.ts_ms
        self.row.exit_reason = reason
        self.row.time_to_exit_seconds = max(0.0, (snapshot.ts_ms - self.row.entry_ts_ms) / 1000.0)
        if self.row.fill_status != "filled" or self.row.contracts is None:
            return
        self.row.realized_sim_pnl = _money(self.row.contracts * bid - self.row.capital_allocated)
        self.row.realized_return_pct = _pct(self.row.realized_sim_pnl, self.row.capital_allocated)

    def _mark_no_normalization(self) -> None:
        self.row.expired = True
        self.row.closed = False
        self.row.normalization_hit = False
        self.row.exit_status = NO_NORMALIZATION_STATUS
        self.row.no_exit_reason = NO_NORMALIZATION_STATUS

    def _mark_unclean(self, reason: str) -> None:
        if reason not in self.row.clean_reasons:
            self.row.clean_reasons.append(reason)
        self.row.clean_data = False


def create_paper_exit_trackers_for_signal(
    signal: OverreactionSignal,
    *,
    exit_policies: Iterable[str] | None = None,
    signal_snapshot: MarketSnapshot | None = None,
    k_status: str | None = None,
    valid_k: bool | None = None,
    signal_type: str = "official_80",
    source_type: str | None = None,
    threshold_bucket: str | int | float | None = None,
    window_end_ts: int | None = None,
    capital_per_signal: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL,
    fill_mode: str = DEFAULT_PAPER_FILL_MODE,
) -> list[PaperExitTradeTracker]:
    return [
        PaperExitTradeTracker(
            signal,
            exit_policy=policy_id,
            signal_snapshot=signal_snapshot,
            k_status=k_status,
            valid_k=valid_k,
            signal_type=signal_type,
            source_type=source_type,
            threshold_bucket=threshold_bucket,
            window_end_ts=window_end_ts,
            capital_per_signal=capital_per_signal,
            fill_mode=fill_mode,
        )
        for policy_id in (exit_policies or DEFAULT_PAPER_EXIT_POLICIES)
    ]


def clean_reasons_for_signal(
    signal: OverreactionSignal,
    *,
    signal_snapshot: MarketSnapshot | None = None,
    k_status: str | None = None,
    valid_k: bool | None = None,
) -> list[str]:
    reasons: list[str] = []
    status = k_status or (signal_snapshot.price_to_beat_status if signal_snapshot is not None else "unknown")
    is_valid_k = bool(valid_k) if valid_k is not None else status == "valid_k"
    if not is_valid_k:
        reasons.append("missing_k" if status in {"missing", "missing_open_tick", "unknown", "not_tracked"} else str(status))
    if signal.underdog_ask is None:
        reasons.append("missing_entry_ask")
    if signal.underdog_bid is None:
        reasons.append("missing_entry_bid")
    if signal.underdog_ask is None or signal.underdog_bid is None:
        reasons.append("one_sided_book")
    if signal_snapshot is not None:
        if signal_snapshot.chainlink_ts_source is None:
            reasons.append("stale_feed")
        elif signal_snapshot.ts_ms - int(signal_snapshot.chainlink_ts_source) > 10_000:
            reasons.append("stale_feed")
        for warning in signal_snapshot.warnings:
            text = str(warning)
            if "stale" in text.lower():
                reasons.append("stale_feed")
            elif "one_sided" in text.lower() or "one-sided" in text.lower():
                reasons.append("one_sided_book")
    return _dedupe(reasons)



def summarize_paper_strategies(
    rows: Iterable[ForwardPaperSignalRow],
    *,
    strategy_ids: Iterable[str] | None = None,
    current_ts_ms: int | None = None,
) -> list[dict[str, Any]]:
    """Build compact per-strategy simulated edge state from paper rows.

    Research-only: live_edge is current observed underdog BID minus entry ASK.
    It is named edge, not PnL, and never implies execution or trading.
    """
    row_list = list(rows)
    ordered_ids = list(strategy_ids or [])
    for row in row_list:
        sid = row.signal_type or "unknown"
        if sid not in ordered_ids:
            ordered_ids.append(sid)
    if not ordered_ids:
        ordered_ids = ["official_80"]
    return [_paper_strategy_summary(sid, [r for r in row_list if (r.signal_type or "unknown") == sid], current_ts_ms=current_ts_ms) for sid in ordered_ids]


def _paper_strategy_summary(strategy_id: str, rows: list[ForwardPaperSignalRow], *, current_ts_ms: int | None = None) -> dict[str, Any]:
    open_rows = [r for r in rows if not r.closed]
    closed_rows = [r for r in rows if r.closed]
    live_edges = [_edge(r.final_exit_bid_before_close, r.entry_ask) for r in open_rows]
    best_edges = [r.best_exit_edge_cents for r in rows]
    final_edges = [r.final_exit_edge_cents for r in closed_rows]
    filled_rows = [r for r in rows if r.fill_status == "filled"]
    filled_open_rows = [r for r in open_rows if r.fill_status == "filled"]
    filled_closed_rows = [r for r in closed_rows if r.fill_status == "filled"]
    avg_final_returns = [r.final_paper_return_pct for r in filled_closed_rows]
    avg_best_returns = [r.max_paper_return_pct for r in filled_rows]
    final_positive_rows = [r for r in filled_closed_rows if r.final_paper_pnl is not None]
    total_count = len(rows)
    return {
        "strategy_id": strategy_id,
        "display_name": _strategy_display_name(strategy_id),
        "signal_type": strategy_id,
        "open_count": len(open_rows),
        "open_trades": len(open_rows),
        "closed_count": len(closed_rows),
        "completed_count": len(closed_rows),
        "completed_trades": len(closed_rows),
        "total_count": total_count,
        "total_trades": total_count,
        "clean_count": sum(1 for r in rows if r.clean_data),
        "clean_trades": sum(1 for r in rows if r.clean_data),
        "filled_trades": len(filled_rows),
        "live_edge_cents": _sum_optional(live_edges),
        "best_edge_cents_total": _sum_optional(best_edges),
        "avg_best_edge_cents": _avg(best_edges),
        "realized_final_edge_cents_total": _sum_optional(final_edges),
        "avg_final_edge_cents": _avg(final_edges),
        "win_rate_final_pnl_positive": (sum(1 for r in final_positive_rows if (r.final_paper_pnl or 0) > 0) / len(final_positive_rows)) if final_positive_rows else None,
        "win_rate_plus_03c": _rate(rows, "hit_plus_03c"),
        "win_rate_plus_05c": _rate(rows, "hit_plus_05c"),
        "win_rate_plus_5c": _rate(rows, "hit_plus_05c"),
        "win_rate_plus_10c": _rate(rows, "hit_plus_10c"),
        "hit_030_rate": _rate(rows, "hit_030"),
        "hit_035_rate": _rate(rows, "hit_035"),
        "hit_040_rate": _rate(rows, "hit_040"),
        "total_live_paper_pnl": _sum_optional(r.live_paper_pnl for r in filled_open_rows),
        "total_final_paper_pnl": _sum_optional(r.final_paper_pnl for r in filled_closed_rows),
        "total_best_paper_pnl": _sum_optional(r.max_paper_pnl for r in filled_rows),
        "avg_final_return_pct": _avg(avg_final_returns),
        "avg_best_return_pct": _avg(avg_best_returns),
        "worst_paper_pnl": _min_list(r.worst_paper_pnl for r in filled_rows),
        "current_positions": [_paper_position_state(r, current_ts_ms=current_ts_ms) for r in open_rows[-10:]],
    }


def _paper_position_state(row: ForwardPaperSignalRow, *, current_ts_ms: int | None = None) -> dict[str, Any]:
    age_seconds = None
    if current_ts_ms is not None:
        age_seconds = max(0.0, (int(current_ts_ms) - int(row.signal_ts_ms)) / 1000.0)
    return {
        "signal_id": row.signal_id,
        "side": row.underdog_outcome,
        "underdog": row.underdog_outcome,
        "entry_ask": row.entry_ask,
        "contracts": row.contracts,
        "current_bid": row.final_exit_bid_before_close,
        "live_value": row.current_value,
        "live_paper_pnl": row.live_paper_pnl,
        "return_pct": row.live_paper_return_pct,
        "live_edge": _edge(row.final_exit_bid_before_close, row.entry_ask),
        "best_edge": row.best_exit_edge_cents,
        "age_seconds": age_seconds,
        "fill_status": row.fill_status,
        "clean_data": row.clean_data,
    }


def _strategy_display_name(strategy_id: str) -> str:
    if strategy_id == "official_80":
        return "Official 80"
    if strategy_id.startswith("threshold_"):
        suffix = strategy_id.rsplit("_", 1)[-1]
        return f"Threshold {suffix} (paper-only)"
    return strategy_id.replace("_", " ").title()

def summarize_paper_rows(rows: Iterable[ForwardPaperSignalRow]) -> dict[str, Any]:
    row_list = list(rows)
    return {
        "overall": _summary_group(row_list),
        "by_signal_type": _group_summary(row_list, lambda r: r.signal_type or "unknown"),
        "by_valid_k": _group_summary(row_list, lambda r: f"valid_k={bool(r.valid_k)}"),
        "by_clean_data": _group_summary(row_list, lambda r: f"clean_data={bool(r.clean_data)}"),
        "by_signal_type_clean_data": _group_summary(row_list, lambda r: f"{r.signal_type or 'unknown'}|clean_data={bool(r.clean_data)}"),
    }


def summarize_paper_exit_rows(
    rows: Iterable[PaperExitTradeRow],
    *,
    strategy_ids: Iterable[str] | None = None,
    exit_policies: Iterable[str] | None = None,
    current_ts_ms: int | None = None,
) -> dict[str, Any]:
    row_list = list(rows)
    strategy_exit_rows = summarize_paper_exit_strategies(
        row_list,
        strategy_ids=strategy_ids,
        exit_policies=exit_policies,
        current_ts_ms=current_ts_ms,
    )
    return {
        "overall": _exit_summary_group(row_list),
        "by_signal_type": _exit_group_summary(row_list, lambda r: r.signal_type or "unknown"),
        "by_exit_policy": _exit_group_summary(row_list, lambda r: r.exit_policy or "unknown"),
        "by_signal_type_exit_policy": {
            f"{row['strategy_id']}|{row['exit_policy']}": row for row in strategy_exit_rows
        },
        "strategy_exit_matrix": strategy_exit_rows,
        "note": "Final Sim PnL uses entry underdog ASK and exit/current underdog BID for filled simulated positions only; no real trading.",
    }


def summarize_paper_exit_strategies(
    rows: Iterable[PaperExitTradeRow],
    *,
    strategy_ids: Iterable[str] | None = None,
    exit_policies: Iterable[str] | None = None,
    current_ts_ms: int | None = None,
) -> list[dict[str, Any]]:
    row_list = list(rows)
    ordered_strategies = list(strategy_ids or [])
    for row in row_list:
        sid = row.signal_type or "unknown"
        if sid not in ordered_strategies:
            ordered_strategies.append(sid)
    if not ordered_strategies:
        ordered_strategies = list(DEFAULT_PAPER_STRATEGIES)
    ordered_policies = list(exit_policies or [])
    for row in row_list:
        if row.exit_policy not in ordered_policies:
            ordered_policies.append(row.exit_policy)
    if not ordered_policies:
        ordered_policies = list(DEFAULT_PAPER_EXIT_POLICIES)
    out: list[dict[str, Any]] = []
    for strategy_id in ordered_strategies:
        for policy_id in ordered_policies:
            grouped = [r for r in row_list if (r.signal_type or "unknown") == strategy_id and r.exit_policy == policy_id]
            out.append(_paper_exit_strategy_summary(strategy_id, policy_id, grouped, current_ts_ms=current_ts_ms))
    return out


def _paper_exit_strategy_summary(
    strategy_id: str,
    policy_id: str,
    rows: list[PaperExitTradeRow],
    *,
    current_ts_ms: int | None = None,
) -> dict[str, Any]:
    spec = exit_policy_spec(policy_id)
    base = _exit_summary_group(rows)
    return {
        "strategy_id": strategy_id,
        "display_name": _strategy_display_name(strategy_id),
        "signal_type": strategy_id,
        "exit_policy": policy_id,
        "exit_policy_display": spec.display_name,
        "policy_kind": spec.kind,
        "attempts_count": base["attempts_count"],
        "total_trades": base["trades_count"],
        "sim_positions": base["sim_positions"],
        "filled_positions": base["filled_positions"],
        "rejected_attempts": base["rejected_attempts"],
        "rejection_rate": base["rejection_rate"],
        "open_positions": base["open_positions"],
        "normalized_positions": base["normalized_positions"],
        "no_exit_positions": base["no_exit_positions"],
        "open_trades": base["open_trades"],
        "closed_trades": base["closed_trades"],
        "completed_trades": base["closed_trades"],
        "normalized_trades": base["normalized_trades"],
        "no_exit_trades": base["no_exit_trades"],
        "filled_trades": base["filled_trades"],
        "clean_trades": base["clean_trades"],
        "hit_rate": base["hit_rate"],
        "hit_rate_clean": base["hit_rate_clean"],
        "win_rate": base["win_rate"],
        "wr_closed": base["win_rate"],
        "wr": base["win_rate"],
        "win_rate_clean": base["win_rate_clean"],
        "sim_win_rate": base["sim_win_rate"],
        "sim_win_rate_clean": base["sim_win_rate_clean"],
        "avg_pnl": base["avg_realized_sim_pnl"],
        "avg_realized_sim_pnl": base["avg_realized_sim_pnl"],
        "median_realized_sim_pnl": base["median_realized_sim_pnl"],
        "total_pnl": base["total_realized_sim_pnl"],
        "total_realized_sim_pnl": base["total_realized_sim_pnl"],
        "final_sim_pnl": base["total_final_sim_pnl"],
        "total_final_sim_pnl": base["total_final_sim_pnl"],
        "avg_final_sim_pnl": base["avg_final_sim_pnl"],
        "median_final_sim_pnl": base["median_final_sim_pnl"],
        "best_final_sim_pnl": base["best_final_sim_pnl"],
        "worst_final_sim_pnl": base["worst_final_sim_pnl"],
        "avg_final_sim_return_pct": base["avg_final_sim_return_pct"],
        "median_final_sim_return_pct": base["median_final_sim_return_pct"],
        "avg_seconds_to_normalize": base["avg_seconds_to_normalize"],
        "median_seconds_to_normalize": base["median_seconds_to_normalize"],
        "avg_return_pct": base["avg_realized_return_pct"],
        "avg_realized_return_pct": base["avg_realized_return_pct"],
        "median_realized_return_pct": base["median_realized_return_pct"],
        "median_exit_time_seconds": base["median_time_to_exit_seconds"],
        "median_time_to_exit_seconds": base["median_time_to_exit_seconds"],
        "open_mark_to_market_pnl": base["total_open_mark_to_market_pnl"],
        "total_open_mark_to_market_pnl": base["total_open_mark_to_market_pnl"],
        "live_mark_to_market_pnl": base["total_live_mark_to_market_pnl"],
        "total_live_mark_to_market_pnl": base["total_live_mark_to_market_pnl"],
        "total_no_exit_mark_to_market_pnl": base["total_no_exit_mark_to_market_pnl"],
        "avg_open_mark_to_market_return_pct": base["avg_open_mark_to_market_return_pct"],
        "avg_live_mark_to_market_return_pct": base["avg_live_mark_to_market_return_pct"],
        "valid_k_trades": base["valid_k_trades"],
        "missing_k_trades": base["missing_k_trades"],
        "stale_feed_trades": base["stale_feed_trades"],
        "insufficient_top_ask_size_trades": base["insufficient_top_ask_size_trades"],
        "clean_sample_rate": base["clean_sample_rate"],
        "current_target_bid": _latest_value(r.dynamic_target_bid for r in rows if _is_open_exit_row(r)),
        "current_target_label": _latest_value(r.dynamic_target_label for r in rows if _is_open_exit_row(r)),
        "current_target": _format_target(_latest_value(r.dynamic_target_bid for r in rows if _is_open_exit_row(r)), _latest_value(r.dynamic_target_label for r in rows if _is_open_exit_row(r))),
        "current_positions": [_paper_exit_position_state(r, current_ts_ms=current_ts_ms) for r in rows if _is_open_exit_row(r)][-10:],
    }


def _paper_exit_position_state(row: PaperExitTradeRow, *, current_ts_ms: int | None = None) -> dict[str, Any]:
    age_seconds = None
    if current_ts_ms is not None:
        age_seconds = max(0.0, (int(current_ts_ms) - int(row.entry_ts_ms)) / 1000.0)
    target = row.dynamic_target_bid
    spec = exit_policy_spec(row.exit_policy)
    if target is None and spec.delta is not None and row.entry_ask is not None:
        target = round(row.entry_ask + spec.delta, 10)
    elif target is None and spec.target_bid is not None:
        target = spec.target_bid
    return {
        "trade_id": row.trade_id,
        "signal_id": row.parent_signal_id,
        "strategy_id": row.signal_type,
        "display_name": _strategy_display_name(row.signal_type),
        "exit_policy": row.exit_policy,
        "exit_policy_display": row.exit_policy_display,
        "target": target,
        "current_target_bid": row.dynamic_target_bid,
        "current_target_label": row.dynamic_target_label,
        "exit_status": row.exit_status,
        "side": row.underdog_outcome,
        "underdog": row.underdog_outcome,
        "entry_ask": row.entry_ask,
        "contracts": row.contracts,
        "current_bid": row.current_bid,
        "live_value": row.current_value,
        "open_mark_to_market_pnl": row.open_mark_to_market_pnl,
        "live_mark_to_market_pnl": row.live_mark_to_market_pnl,
        "final_sim_pnl": _paper_exit_final_sim_pnl(row),
        "final_sim_return_pct": _paper_exit_final_sim_return_pct(row),
        "return_pct": row.open_mark_to_market_return_pct,
        "live_return_pct": row.live_mark_to_market_return_pct,
        "age_seconds": age_seconds,
        "fill_status": row.fill_status,
        "clean_data": row.clean_data,
    }


def rebuild_paper_rows_from_snapshots(
    signals: Iterable[OverreactionSignal],
    snapshots: Iterable[MarketSnapshot],
    *,
    signal_type: str = "official_80",
    window_end_ts_by_market: dict[str, int] | None = None,
    capital_per_signal: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL,
    fill_mode: str = DEFAULT_PAPER_FILL_MODE,
) -> list[ForwardPaperSignalRow]:
    snapshot_list = sorted(list(snapshots), key=lambda s: s.ts_ms)
    rows: list[ForwardPaperSignalRow] = []
    for signal in signals:
        signal_snapshot = next((s for s in snapshot_list if s.market_slug == signal.market_slug and s.ts_ms >= signal.signal_ts_ms), None)
        tracker = ForwardPaperTracker(
            signal,
            signal_snapshot=signal_snapshot,
            signal_type=signal_type,
            window_end_ts=(window_end_ts_by_market or {}).get(signal.market_slug),
            capital_per_signal=capital_per_signal,
            fill_mode=fill_mode,
        )
        for snap in snapshot_list:
            if snap.market_slug == signal.market_slug and snap.ts_ms >= signal.signal_ts_ms:
                tracker.update(snap)
        rows.append(tracker.row)
    return rows


def rebuild_paper_exit_trades_from_snapshots(
    signals: Iterable[OverreactionSignal],
    snapshots: Iterable[MarketSnapshot],
    *,
    signal_type: str = "official_80",
    exit_policies: Iterable[str] | None = None,
    window_end_ts_by_market: dict[str, int] | None = None,
    capital_per_signal: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL,
    fill_mode: str = DEFAULT_PAPER_FILL_MODE,
) -> list[PaperExitTradeRow]:
    snapshot_list = sorted(list(snapshots), key=lambda s: s.ts_ms)
    rows: list[PaperExitTradeRow] = []
    for signal in signals:
        signal_snapshot = next((s for s in snapshot_list if s.market_slug == signal.market_slug and s.ts_ms >= signal.signal_ts_ms), None)
        trackers = create_paper_exit_trackers_for_signal(
            signal,
            exit_policies=exit_policies,
            signal_snapshot=signal_snapshot,
            signal_type=signal_type,
            window_end_ts=(window_end_ts_by_market or {}).get(signal.market_slug),
            capital_per_signal=capital_per_signal,
            fill_mode=fill_mode,
        )
        for snap in snapshot_list:
            if snap.market_slug != signal.market_slug or snap.ts_ms < signal.signal_ts_ms:
                continue
            for tracker in trackers:
                tracker.update(snap)
        rows.extend(tracker.row for tracker in trackers)
    return rows


def load_signals_csv(path: str | Path) -> list[OverreactionSignal]:
    with Path(path).open(newline="", encoding="utf-8") as fh:
        return [OverreactionSignal(**_coerce_signal_row(row)) for row in csv.DictReader(fh)]


def load_snapshots_jsonl(path: str | Path) -> list[MarketSnapshot]:
    from pm_sports.research.crypto_5m.schemas import NormalizedOrderBook

    rows: list[MarketSnapshot] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            data = json.loads(line)
            data["up"] = NormalizedOrderBook(**data["up"])
            data["down"] = NormalizedOrderBook(**data["down"])
            rows.append(MarketSnapshot(**data))
    return rows


def write_paper_csv(path: str | Path, rows: Iterable[ForwardPaperSignalRow]) -> None:
    row_list = [row.to_dict() for row in rows]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=[f.name for f in fields(ForwardPaperSignalRow)], extrasaction="ignore")
        writer.writeheader()
        for row in row_list:
            writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (list, dict, tuple)) else v for k, v in row.items()})


def write_paper_exit_trades_csv(path: str | Path, rows: Iterable[PaperExitTradeRow]) -> None:
    row_list = [row.to_dict() for row in rows]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=[f.name for f in fields(PaperExitTradeRow)], extrasaction="ignore")
        writer.writeheader()
        for row in row_list:
            writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (list, dict, tuple)) else v for k, v in row.items()})


def _summary_group(rows: list[ForwardPaperSignalRow]) -> dict[str, Any]:
    count = len(rows)
    clean_count = sum(1 for r in rows if r.clean_data)
    return {
        "signals_count": count,
        "clean_signals_count": clean_count,
        "win_rate_plus_03c": _rate(rows, "hit_plus_03c"),
        "win_rate_plus_05c": _rate(rows, "hit_plus_05c"),
        "win_rate_plus_10c": _rate(rows, "hit_plus_10c"),
        "pct_hit_030": _rate(rows, "hit_030"),
        "pct_hit_035": _rate(rows, "hit_035"),
        "pct_hit_040": _rate(rows, "hit_040"),
        "pct_hit_045": _rate(rows, "hit_045"),
        "pct_hit_050": _rate(rows, "hit_050"),
        "avg_best_exit_edge_cents": _avg(r.best_exit_edge_cents for r in rows),
        "median_best_exit_edge_cents": _median(r.best_exit_edge_cents for r in rows),
        "avg_final_exit_edge_cents": _avg(r.final_exit_edge_cents for r in rows),
        "median_final_exit_edge_cents": _median(r.final_exit_edge_cents for r in rows),
        "filled_trades": sum(1 for r in rows if r.fill_status == "filled"),
        "total_live_paper_pnl": _sum_optional(r.live_paper_pnl for r in rows if not r.closed and r.fill_status == "filled"),
        "total_final_paper_pnl": _sum_optional(r.final_paper_pnl for r in rows if r.closed and r.fill_status == "filled"),
        "total_best_paper_pnl": _sum_optional(r.max_paper_pnl for r in rows if r.fill_status == "filled"),
        "avg_final_return_pct": _avg(r.final_paper_return_pct for r in rows if r.closed and r.fill_status == "filled"),
        "avg_best_return_pct": _avg(r.max_paper_return_pct for r in rows if r.fill_status == "filled"),
    }


def _group_summary(rows: list[ForwardPaperSignalRow], key_fn: Any) -> dict[str, Any]:
    groups: dict[str, list[ForwardPaperSignalRow]] = {}
    for row in rows:
        groups.setdefault(str(key_fn(row)), []).append(row)
    return {key: _summary_group(group_rows) for key, group_rows in sorted(groups.items())}


def _exit_summary_group(rows: list[PaperExitTradeRow]) -> dict[str, Any]:
    count = len(rows)
    filled = [r for r in rows if r.fill_status == "filled"]
    closed_filled = [r for r in filled if r.closed and r.realized_sim_pnl is not None]
    clean_closed_filled = [r for r in closed_filled if r.clean_data]
    open_filled = [r for r in filled if _is_open_exit_row(r)]
    unresolved_filled = [r for r in filled if not r.closed]
    no_exit_filled = [r for r in filled if r.exit_status == NO_NORMALIZATION_STATUS]
    normalized_rows = [r for r in filled if r.normalization_hit]
    clean_rows = [r for r in rows if r.clean_data]
    clean_filled_rows = [r for r in filled if r.clean_data]
    clean_normalized_rows = [r for r in normalized_rows if r.clean_data]
    no_exit_rows = [r for r in filled if r.exit_status == NO_NORMALIZATION_STATUS]
    final_sim_pnls = [_paper_exit_final_sim_pnl(r) for r in filled]
    final_sim_returns = [_paper_exit_final_sim_return_pct(r) for r in filled]
    clean_final_sim_pnls = [_paper_exit_final_sim_pnl(r) for r in clean_filled_rows]
    normalized_time_to_exit = [r.time_to_exit_seconds for r in normalized_rows if r.time_to_exit_seconds is not None]
    return {
        "attempts_count": count,
        "trades_count": count,
        "total_trades": count,
        "sim_positions": len(filled),
        "filled_positions": len(filled),
        "rejected_attempts": count - len(filled),
        "rejection_rate": ((count - len(filled)) / count) if count else None,
        "open_positions": len(open_filled),
        "normalized_positions": len(normalized_rows),
        "no_exit_positions": len(no_exit_rows),
        "open_trades": sum(1 for r in rows if _is_open_exit_row(r)),
        "closed_trades": sum(1 for r in rows if r.closed),
        "normalized_trades": len(normalized_rows),
        "no_exit_trades": len(no_exit_rows),
        "filled_trades": len(filled),
        "clean_trades": sum(1 for r in rows if r.clean_data),
        "clean_closed_filled_trades": len(clean_closed_filled),
        "clean_sample_rate": (sum(1 for r in rows if r.clean_data) / count) if count else None,
        "hit_rate": (len(normalized_rows) / len(filled)) if filled else None,
        "hit_rate_clean": (len(clean_normalized_rows) / len(clean_filled_rows)) if clean_filled_rows else None,
        "win_rate": _win_rate(closed_filled),
        "win_rate_clean": _win_rate(clean_closed_filled),
        "sim_win_rate": _rate_positive(final_sim_pnls),
        "sim_win_rate_clean": _rate_positive(clean_final_sim_pnls),
        "avg_realized_sim_pnl": _avg(r.realized_sim_pnl for r in closed_filled),
        "median_realized_sim_pnl": _median(r.realized_sim_pnl for r in closed_filled),
        "total_realized_sim_pnl": _sum_optional(r.realized_sim_pnl for r in closed_filled),
        "avg_realized_return_pct": _avg(r.realized_return_pct for r in closed_filled),
        "median_realized_return_pct": _median(r.realized_return_pct for r in closed_filled),
        "median_time_to_exit_seconds": _median(r.time_to_exit_seconds for r in closed_filled),
        "avg_time_to_exit_seconds": _avg(r.time_to_exit_seconds for r in closed_filled),
        "total_final_sim_pnl": _sum_optional(final_sim_pnls),
        "avg_final_sim_pnl": _avg(final_sim_pnls),
        "median_final_sim_pnl": _median(final_sim_pnls),
        "best_final_sim_pnl": _max_list(final_sim_pnls),
        "worst_final_sim_pnl": _min_list(final_sim_pnls),
        "avg_final_sim_return_pct": _avg(final_sim_returns),
        "median_final_sim_return_pct": _median(final_sim_returns),
        "avg_seconds_to_normalize": _avg(normalized_time_to_exit),
        "median_seconds_to_normalize": _median(normalized_time_to_exit),
        "total_open_mark_to_market_pnl": _sum_optional(r.open_mark_to_market_pnl for r in open_filled),
        "avg_open_mark_to_market_return_pct": _avg(r.open_mark_to_market_return_pct for r in open_filled),
        "total_live_mark_to_market_pnl": _sum_optional(r.live_mark_to_market_pnl for r in unresolved_filled),
        "avg_live_mark_to_market_return_pct": _avg(r.live_mark_to_market_return_pct for r in unresolved_filled),
        "total_no_exit_mark_to_market_pnl": _sum_optional(r.live_mark_to_market_pnl for r in no_exit_filled),
        "valid_k_trades": sum(1 for r in rows if r.valid_k),
        "missing_k_trades": sum(1 for r in rows if not r.valid_k),
        "stale_feed_trades": sum(1 for r in rows if r.stale_feed),
        "insufficient_top_ask_size_trades": sum(1 for r in rows if r.fill_status == "insufficient_top_ask_size"),
        "exit_reason_counts": _count_values(r.exit_reason for r in rows if r.exit_reason),
        "exit_status_counts": _count_values(r.exit_status for r in rows if r.exit_status),
    }


def _exit_group_summary(rows: list[PaperExitTradeRow], key_fn: Any) -> dict[str, Any]:
    groups: dict[str, list[PaperExitTradeRow]] = {}
    for row in rows:
        groups.setdefault(str(key_fn(row)), []).append(row)
    return {key: _exit_summary_group(group_rows) for key, group_rows in sorted(groups.items())}


def _win_rate(rows: list[PaperExitTradeRow]) -> float | None:
    if not rows:
        return None
    return sum(1 for row in rows if (row.realized_sim_pnl or 0.0) > 0.0) / len(rows)


def _is_open_exit_row(row: PaperExitTradeRow) -> bool:
    return row.fill_status == "filled" and not row.closed and row.exit_status == "open"


def _paper_exit_final_sim_pnl(row: PaperExitTradeRow) -> float | None:
    if row.fill_status != "filled":
        return None
    if row.closed:
        return row.realized_sim_pnl
    return row.live_mark_to_market_pnl


def _paper_exit_final_sim_return_pct(row: PaperExitTradeRow) -> float | None:
    if row.fill_status != "filled":
        return None
    if row.closed:
        return row.realized_return_pct
    return row.live_mark_to_market_return_pct


def _rate_positive(values: Iterable[float | None]) -> float | None:
    value_list = [value for value in values if value is not None]
    if not value_list:
        return None
    return sum(1 for value in value_list if value > 0.0) / len(value_list)


def _latest_value(values: Iterable[Any]) -> Any:
    latest = None
    for value in values:
        if value is not None:
            latest = value
    return latest


def _format_target(target: float | None, label: str | None) -> str | None:
    if target is None and label is None:
        return None
    if target is None:
        return str(label)
    return f"{target:.3f} ({label})" if label else f"{target:.3f}"


def _rate(rows: list[ForwardPaperSignalRow], attr: str) -> float | None:
    if not rows:
        return None
    return sum(1 for row in rows if bool(getattr(row, attr))) / len(rows)



def _edge(current_bid: float | None, entry_ask: float | None) -> float | None:
    if current_bid is None or entry_ask is None:
        return None
    return round(float(current_bid) - float(entry_ask), 10)


def _sum_optional(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return round(sum(clean), 10) if clean else None


def _min_list(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return min(clean) if clean else None


def _max_list(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return max(clean) if clean else None


def _money(value: float | None) -> float | None:
    return round(float(value), 10) if value is not None else None


def _pct(value: float | None, base: float | None) -> float | None:
    if value is None or base in {None, 0}:
        return None
    return round(float(value) / float(base) * 100.0, 10)


def _avg(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return sum(clean) / len(clean) if clean else None


def _median(values: Iterable[float | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return statistics.median(clean) if clean else None


def _max_optional(a: float | None, b: float) -> float:
    return b if a is None else max(a, b)


def _min_optional(a: float | None, b: float) -> float:
    return b if a is None else min(a, b)


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value and value not in seen:
            out.append(value)
            seen.add(value)
    return out


def _count_values(values: Iterable[str | None]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        if not value:
            continue
        counts[str(value)] = counts.get(str(value), 0) + 1
    return counts


def _snapshot_has_stale_feed(snapshot: MarketSnapshot) -> bool:
    if snapshot.chainlink_ts_source is None:
        return True
    if snapshot.ts_ms - int(snapshot.chainlink_ts_source) > 10_000:
        return True
    return any("stale" in str(warning).lower() for warning in snapshot.warnings)


def _coerce_signal_row(row: dict[str, str]) -> dict[str, Any]:
    floats = {
        "seconds_from_start",
        "time_remaining_seconds",
        "favored_mid",
        "underdog_bid",
        "underdog_ask",
        "underdog_mid",
        "underdog_spread",
        "underdog_top_ask_size",
        "up_mid",
        "down_mid",
        "k_price",
        "btc_price",
        "btc_distance_bps",
    }
    out: dict[str, Any] = {}
    for key, value in row.items():
        if value == "":
            out[key] = None if key in floats or key == "signal_ts_ms" else value
        elif key == "signal_ts_ms":
            out[key] = int(float(value))
        elif key in floats:
            out[key] = float(value)
        elif key == "warnings":
            try:
                out[key] = json.loads(value) if value else []
            except json.JSONDecodeError:
                out[key] = [value]
        else:
            out[key] = value
    out.setdefault("warnings", [])
    return out
