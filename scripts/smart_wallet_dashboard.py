#!/usr/bin/env python3
"""Local Streamlit dashboard for smart-wallet research artifacts.

Launch from the project root with:

    PYTHONPATH=src streamlit run scripts/smart_wallet_dashboard.py

This dashboard is intentionally local/read-only. It reads generated reports from
``data/reports/smart_wallets`` and does not call authenticated endpoints, sign,
place orders, cancel orders, touch brokers, or integrate with execution/paper
trading modules.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import pandas as pd

try:
    import streamlit as st
except ModuleNotFoundError as exc:  # pragma: no cover - exercised outside tests
    raise SystemExit("Streamlit is not installed. Run: python3 -m pip install -r requirements-dashboard.txt") from exc

try:  # Plotly is optional at runtime; Streamlit native charts are the fallback.
    import plotly.express as px
except ModuleNotFoundError:  # pragma: no cover - depends on optional env
    px = None  # type: ignore[assignment]

from pm_sports.dashboard.smart_wallet_components import (
    CSS_STYLE,
    format_int,
    format_money,
    format_pct,
    metric_card,
    safe_dataframe,
    short_addr,
    status_badge,
)
from pm_sports.dashboard.smart_wallet_loaders import (
    discover_batch_runs,
    discover_smart_wallet_runs,
    discover_universe_runs,
    load_batch_artifacts,
    load_run_artifacts,
    load_universe_artifacts,
)
from pm_sports.dashboard.smart_wallet_metrics import add_research_scores, compute_research_gate, summarize_artifacts

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORTS_DIR = PROJECT_ROOT / "data" / "reports" / "smart_wallets"
KNOWN_RUN_NAME = "0x874ebda877_20260504T173701Z"
KNOWN_BATCH_NAME = "batch_20260504T185930Z"
ALL_CONDITIONS = "All conditions"
ALL_WALLETS = "All wallets"


@st.cache_data(show_spinner=False)
def _cached_discover_runs(base_dir_str: str) -> list[str]:
    return [str(path) for path in discover_smart_wallet_runs(Path(base_dir_str))]


@st.cache_data(show_spinner=False)
def _cached_discover_batches(base_dir_str: str) -> list[str]:
    return [str(path) for path in discover_batch_runs(Path(base_dir_str))]


@st.cache_data(show_spinner=False)
def _cached_discover_universe_runs(base_dir_str: str) -> list[str]:
    return [str(path) for path in discover_universe_runs(Path(base_dir_str))]


@st.cache_data(show_spinner=False)
def _cached_load_run(run_dir_str: str) -> dict[str, Any]:
    return load_run_artifacts(Path(run_dir_str))


@st.cache_data(show_spinner=False)
def _cached_load_batch(batch_dir_str: str) -> dict[str, Any]:
    return load_batch_artifacts(Path(batch_dir_str))


@st.cache_data(show_spinner=False)
def _cached_load_universe(universe_dir_str: str) -> dict[str, Any]:
    return load_universe_artifacts(Path(universe_dir_str))


@st.cache_data(show_spinner=False)
def _cached_read_markdown(path_str: str) -> str:
    path = Path(path_str)
    if not path.exists() or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


@st.cache_data(show_spinner=False)
def _cached_assessment_reports(base_dir_str: str) -> list[str]:
    base_dir = Path(base_dir_str)
    if not base_dir.exists():
        return []
    return [str(path) for path in sorted(base_dir.glob("current_state_assessment_*.md"), reverse=True)]


def main() -> None:
    st.set_page_config(page_title="Smart Wallet Research", layout="wide", initial_sidebar_state="expanded")
    st.markdown(CSS_STYLE, unsafe_allow_html=True)

    st.markdown(
        """
        <div class="sw-hero">
          <h1>Smart Wallet Research</h1>
          <p>Local diagnostic dashboard for wallet-level flow, candidate smart wallet profiles, snapshot coverage, and markout readiness. This is descriptive research: not proof of bot identity, not proof of tradable alpha, and not an execution surface.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    controls = _render_sidebar()
    run_artifacts = controls["run_artifacts"]
    batch_artifacts = controls["batch_artifacts"]
    universe_artifacts = controls["universe_artifacts"]
    filters = controls["filters"]

    if not run_artifacts and not universe_artifacts:
        st.warning("No smart-wallet artifacts found. Point the sidebar to a local reports directory containing run or universe-scale outputs.")
        return

    gate = compute_research_gate(run_artifacts)
    counts = summarize_artifacts(run_artifacts)
    profiles_scored = add_research_scores(_df(run_artifacts, "profiles_df"), gate)
    filtered = _filtered_frames(run_artifacts, profiles_scored, filters)

    _render_safety_callout()

    tabs = st.tabs(["Overview", "Universe", "Execution Detail", "Markets", "Wallets", "Markouts", "Snapshot Coverage", "Batch", "Reports"])
    with tabs[0]:
        _render_overview(run_artifacts, filtered, gate, counts, controls)
    with tabs[1]:
        _render_universe(universe_artifacts, controls)
    with tabs[2]:
        _render_execution_detail(universe_artifacts)
    with tabs[3]:
        _render_markets(run_artifacts, filtered, filters)
    with tabs[4]:
        _render_wallets(run_artifacts, filtered, filters)
    with tabs[5]:
        _render_markouts(run_artifacts, filtered, gate, filters)
    with tabs[6]:
        _render_snapshot_coverage(run_artifacts)
    with tabs[7]:
        _render_batch(batch_artifacts, controls)
    with tabs[8]:
        _render_reports(run_artifacts, batch_artifacts, controls)


def _render_sidebar() -> dict[str, Any]:
    with st.sidebar:
        st.header("Local artifacts")
        base_input = st.text_input("Base reports dir", value=_display_path(DEFAULT_REPORTS_DIR))
        base_dir = _resolve_path(base_input)
        st.caption("Default: data/reports/smart_wallets. Local files only; no network, no auth.")

        run_paths = [Path(path) for path in _cached_discover_runs(str(base_dir))]
        batch_paths = [Path(path) for path in _cached_discover_batches(str(base_dir))]
        universe_paths = [Path(path) for path in _cached_discover_universe_runs(str(base_dir))]

        run_dir = _select_path("Run folder", run_paths, preferred_name=KNOWN_RUN_NAME, empty_label="No run folders found")
        batch_dir = _select_path("Batch folder", batch_paths, preferred_name=KNOWN_BATCH_NAME, empty_label="No batch folders found")
        universe_dir = _select_path("Universe folder", universe_paths, preferred_name="", empty_label="No universe folders found")

        run_artifacts = _cached_load_run(str(run_dir)) if run_dir else {}
        batch_artifacts = _cached_load_batch(str(batch_dir)) if batch_dir else {}
        universe_artifacts = _cached_load_universe(str(universe_dir)) if universe_dir else {}

        st.divider()
        st.header("Filters")
        condition_options = _condition_options(run_artifacts)
        condition_id = st.selectbox("Market / condition", condition_options, index=0)

        wallet_options = _wallet_options(run_artifacts, condition_id)
        wallet = st.selectbox("Wallet", wallet_options, index=0, format_func=lambda value: value if value == ALL_WALLETS else short_addr(value))

        show_raw_tables = st.toggle("Show raw tables", value=False)
        show_warnings_only = st.toggle("Show warnings only", value=False)
        hide_low_sample_wallets = st.toggle("Hide low-sample wallets", value=False)
        realized_pnl_focus = st.toggle("Realized PnL focus", value=True)

        min_trades = st.number_input("Min trades", min_value=0, value=0, step=1)
        min_gross_volume = st.number_input("Min gross volume", value=0.0, step=10.0, format="%.2f")
        min_realized_pnl = st.number_input("Min realized PnL", value=float(-1_000_000.0), step=10.0, format="%.2f")
        min_total_pnl = st.number_input("Min total PnL", value=float(-1_000_000.0), step=10.0, format="%.2f")

        st.caption("Filtros aplican a la vista; no modifican archivos fuente.")

    return {
        "base_dir": base_dir,
        "run_dir": run_dir,
        "batch_dir": batch_dir,
        "universe_dir": universe_dir,
        "run_artifacts": run_artifacts,
        "batch_artifacts": batch_artifacts,
        "universe_artifacts": universe_artifacts,
        "filters": {
            "condition_id": condition_id,
            "wallet": wallet,
            "show_raw_tables": bool(show_raw_tables),
            "show_warnings_only": bool(show_warnings_only),
            "hide_low_sample_wallets": bool(hide_low_sample_wallets),
            "realized_pnl_focus": bool(realized_pnl_focus),
            "min_trades": int(min_trades),
            "min_gross_volume": float(min_gross_volume),
            "min_realized_pnl": float(min_realized_pnl),
            "min_total_pnl": float(min_total_pnl),
        },
    }


def _render_overview(
    artifacts: dict[str, Any],
    filtered: dict[str, pd.DataFrame],
    gate: dict[str, Any],
    counts: dict[str, int | float | str],
    controls: dict[str, Any],
) -> None:
    st.subheader("Run status")
    run_dir = controls.get("run_dir")
    st.caption(f"Selected run: `{_display_path(run_dir) if run_dir else 'none'}`")

    _render_gate_panel(gate)

    blocker = gate.get("blocker") or counts.get("likely_failure_reason")
    if blocker:
        blocker_badges = " ".join(
            status_badge(part.strip(), "danger" if part.strip() in {"NO_ASSET_INTERSECTION", "NO_OK_MARKOUTS"} else "warning")
            for part in str(blocker).split(";")
            if part.strip()
        )
        st.markdown(
            f"<div class=\"sw-callout\"><strong>Blockers:</strong><div class=\"sw-badge-row\">{blocker_badges}</div><div style=\"margin-top:8px;\">Current artifacts stay at Gate 0 unless asset intersection, time overlap, and OK markouts are all present.</div></div>",
            unsafe_allow_html=True,
        )

    metric_items = [
        ("Positions", counts["positions"], "wallet-level positions"),
        ("Trades", counts["trades"], "local trade rows"),
        ("Profiles", counts["profiles"], "candidate smart wallet profiles"),
        ("Markouts", counts["markout_rows"], "horizon-level diagnostics"),
        ("OK Markouts", counts["ok_markouts"], "matched future snapshots"),
        ("Local snapshots", counts["n_snapshots"], "rows loaded from disk"),
        ("Required assets", counts.get("required_assets", 0), "trade assets needing snapshots"),
        ("Asset intersection", counts["asset_intersection_count"], "trade assets ∩ local snapshots"),
    ]
    for row_start in range(0, len(metric_items), 4):
        cols = st.columns(4)
        for col, (title, value, caption) in zip(cols, metric_items[row_start : row_start + 4]):
            with col:
                metric_card(st, title, format_int(value), caption)

    st.subheader("Diagnostic profile overview")
    profiles = filtered["profiles_df"]
    if profiles.empty:
        st.info("No profiles available after filters.")
        return

    sort_key = "realized_pnl" if "realized_pnl" in profiles.columns else "total_pnl"
    top_profiles = profiles.sort_values(sort_key, ascending=False).head(15)
    chart_cols = [column for column in ["proxy_wallet", "realized_pnl", "total_pnl", "gross_volume", "n_trades"] if column in top_profiles.columns]
    display_top = _wallet_display(top_profiles[chart_cols]) if chart_cols else top_profiles
    _render_table(display_top, "Top candidate smart wallet profiles after filters")

    if {"proxy_wallet", "realized_pnl", "total_pnl"}.issubset(top_profiles.columns):
        chart_df = top_profiles.copy()
        chart_df["wallet"] = chart_df["proxy_wallet"].map(short_addr)
        y_column = "realized_pnl" if "realized_pnl" in chart_df.columns else "total_pnl"
        _bar_chart(chart_df, x="wallet", y=y_column, title=f"Top wallets by {y_column} (diagnostic PnL field)", color=None)


def _render_universe(universe_artifacts: dict[str, Any], controls: dict[str, Any]) -> None:
    st.subheader("Universe-scale wallet-level flow")
    st.caption("Universe outputs are bounded public-data diagnostics. Candidate systematic wallet labels are descriptive strategy inference only: not proof of bot identity and not proof of tradable alpha.")
    universe_dir = controls.get("universe_dir")
    st.caption(f"Selected universe folder: `{_display_path(universe_dir) if universe_dir else 'none'}`")
    if not universe_artifacts:
        st.info("No universe-scale campaign folder selected/found. Run `scripts/run_smart_wallet_universe_scale.py` to create one.")
        return

    metadata = universe_artifacts.get("universe_metadata_json") if isinstance(universe_artifacts.get("universe_metadata_json"), dict) else {}
    wallet_features = _df(universe_artifacts, "universe_wallet_features_df")
    watchlist = _df(universe_artifacts, "universe_watchlist_df")
    strategy = _df(universe_artifacts, "universe_strategy_features_df")
    market_summary = _df(universe_artifacts, "market_collection_summary_df")
    trades = _df(universe_artifacts, "universe_trades_df")

    _render_universe_alpha_readiness(metadata)

    total_wallets = int(metadata.get("total_unique_wallets") or _unique_count(wallet_features, "proxy_wallet"))
    total_trades = int(metadata.get("total_trades_collected") or len(trades))
    attempted = int(metadata.get("markets_attempted") or len(market_summary))
    succeeded = int(metadata.get("markets_succeeded") or _status_count(market_summary, {"succeeded", "partial"}))
    partial = int(metadata.get("markets_partial") or _status_count(market_summary, {"partial"}))
    failed = int(metadata.get("markets_failed") or _status_count(market_summary, {"failed"}))

    metric_items = [
        ("Wallets", format_int(total_wallets), "unique proxy wallets"),
        ("Trades", format_int(total_trades), "deduped public trade rows"),
        ("Markets", f"{format_int(succeeded)}/{format_int(attempted)}", f"partial={partial}, failed={failed}"),
        ("Target reached", str(bool(metadata.get("target_reached", False))).lower(), f"target={format_int(metadata.get('target_wallets', 0))}"),
    ]
    cols = st.columns(4)
    for col, (title, value, caption) in zip(cols, metric_items):
        with col:
            metric_card(st, title, value, caption)

    active_counts = _universe_active_counts(wallet_features, metadata)
    cols = st.columns(5)
    for col, threshold in zip(cols, [5, 10, 25, 50, 100]):
        with col:
            metric_card(st, f"Active ≥{threshold}", format_int(active_counts.get(threshold, 0)), "wallet total_trades threshold")

    tier_counts = _value_counts(watchlist, "tier", fallback=metadata.get("watchlist_tier_counts"))
    class_counts = _value_counts(strategy, "classification", fallback=metadata.get("strategy_pattern_counts"))
    c1, c2 = st.columns(2)
    with c1:
        tier_frame = pd.DataFrame([{"tier": key, "wallets": value} for key, value in tier_counts.items()])
        st.markdown("#### Watchlist tiers")
        if tier_frame.empty:
            st.info("No watchlist tiers available. No Tier A is forced.")
        else:
            _bar_chart(tier_frame, x="tier", y="wallets", title="Tier A/B/C counts", color="tier")
    with c2:
        class_frame = pd.DataFrame([{"classification": key, "wallets": value} for key, value in class_counts.items()])
        st.markdown("#### Strategy pattern counts")
        if class_frame.empty:
            st.info("No strategy classifications available.")
        else:
            _bar_chart(class_frame, x="classification", y="wallets", title="Descriptive strategy inference counts", color="classification")

    st.markdown("#### Top watchlist")
    if watchlist.empty:
        st.info("No wallets met conservative Tier A/B/C thresholds. Buenísimo: no estamos forzando Tier A sin evidencia.")
    else:
        display = _wallet_display(watchlist)
        cols = [
            "tier",
            "wallet",
            "classification",
            "confidence",
            "n_markets_seen",
            "total_trades",
            "total_gross_volume",
            "universe_research_score",
            "reason_short",
            "tier_reason",
        ]
        _render_table(display[[column for column in cols if column in display.columns]].head(200), "Universe watchlist")

    st.markdown("#### Wallet universe features")
    if wallet_features.empty:
        st.info("No wallet feature table found.")
    else:
        display = _wallet_display(wallet_features)
        cols = [
            "wallet",
            "n_markets_seen",
            "total_trades",
            "total_gross_volume",
            "universe_research_score",
            "market_concentration_hhi",
            "dominant_market_trade_ratio",
            "repeated_size_ratio",
            "median_interarrival_seconds",
            "interarrival_cv",
        ]
        _render_table(display[[column for column in cols if column in display.columns]].head(300), "Universe wallet features", height=360)
        _scatter_chart(display, x="total_trades", y="total_gross_volume", title="Universe wallets: trades vs gross volume", color=None)

    if not market_summary.empty:
        with st.expander("Market collection summary", expanded=False):
            _render_table(market_summary, "Universe market collection summary", height=320)

    conclusions = universe_artifacts.get("universe_conclusions_md") or ""
    if conclusions:
        with st.expander("Universe conclusions", expanded=False):
            st.markdown(conclusions)


def _render_execution_detail(universe_artifacts: dict[str, Any]) -> None:
    st.subheader("Execution Detail — observed wallet-level execution pattern")
    st.caption("This tab describes observed public trade timing/size/side patterns. It is not an execution surface, not copy-trading, and not proof of tradable alpha.")
    if not universe_artifacts:
        st.info("No universe-scale campaign selected.")
        return
    strategy = _df(universe_artifacts, "universe_strategy_features_df")
    trades = _df(universe_artifacts, "universe_trades_df")
    if strategy.empty and trades.empty:
        st.info("No strategy/trade universe artifacts found.")
        return
    wallets = sorted(set(_non_empty_values(strategy, "proxy_wallet")) | set(_non_empty_values(trades, "proxy_wallet")))
    if not wallets:
        st.info("No wallets available in universe artifacts.")
        return
    selected_wallet = st.selectbox("Wallet", wallets, index=0, format_func=short_addr, key="universe_execution_wallet")
    wallet_strategy = strategy[strategy["proxy_wallet"].astype(str) == str(selected_wallet)] if not strategy.empty and "proxy_wallet" in strategy.columns else pd.DataFrame()
    wallet_trades = trades[trades["proxy_wallet"].astype(str) == str(selected_wallet)].copy() if not trades.empty and "proxy_wallet" in trades.columns else pd.DataFrame()

    row = wallet_strategy.iloc[0].to_dict() if not wallet_strategy.empty else {}
    cols = st.columns(4)
    with cols[0]:
        metric_card(st, "Classification", row.get("classification", "UNKNOWN"), "descriptive strategy inference")
    with cols[1]:
        metric_card(st, "Trades", format_int(row.get("total_trades", len(wallet_trades))), "deduped rows")
    with cols[2]:
        metric_card(st, "Markets", format_int(row.get("n_markets_seen", _unique_count(wallet_trades, "condition_id"))), "conditions seen")
    with cols[3]:
        fallback_gross = wallet_trades.get("gross_volume", pd.Series(dtype=float)).sum() if not wallet_trades.empty else 0
        metric_card(st, "Gross", format_money(row.get("total_gross_volume", fallback_gross)), "wallet-level flow")

    reason = str(row.get("reason_long") or row.get("reason_short") or "").strip()
    if reason:
        st.markdown(f"<div class=\"sw-note\"><strong>Reason:</strong> {html.escape(reason)}</div>", unsafe_allow_html=True)
    next_action = str(row.get("next_research_action") or "").strip()
    if next_action:
        st.markdown(f"<div class=\"sw-action\"><strong>Next research action:</strong> {html.escape(next_action)}</div>", unsafe_allow_html=True)

    if not wallet_strategy.empty:
        _render_table(_wallet_display(wallet_strategy), "Selected wallet strategy features", height=220)
    if wallet_trades.empty:
        st.info("No trade rows for selected wallet.")
        return

    wallet_trades["timestamp_dt"] = _parse_timestamp_series(wallet_trades.get("timestamp", pd.Series(dtype=object)))
    timeline = wallet_trades.dropna(subset=["timestamp_dt"]).sort_values("timestamp_dt").copy()
    if not timeline.empty:
        st.markdown("#### Timeline")
        timeline["trade_order"] = range(1, len(timeline) + 1)
        if px is not None and {"timestamp_dt", "price"}.issubset(timeline.columns):
            fig = px.scatter(
                timeline,
                x="timestamp_dt",
                y="price",
                size="size" if "size" in timeline.columns else None,
                color="side" if "side" in timeline.columns else None,
                hover_data=[column for column in ["condition_id", "outcome", "asset"] if column in timeline.columns],
                title="Observed trade prices over time",
                template="plotly_dark",
            )
            fig.update_layout(margin=dict(l=8, r=8, t=48, b=8), legend_title_text="", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig, use_container_width=True)
        else:
            cols = [column for column in ["timestamp", "side", "size", "price", "condition_id"] if column in timeline.columns]
            _render_table(timeline[cols].head(500), "Wallet trade timeline", height=320)

    st.markdown("#### Trade rows")
    trade_cols = [column for column in ["timestamp", "condition_id", "side", "outcome", "size", "price", "gross_volume", "asset", "transaction_hash"] if column in wallet_trades.columns]
    _render_table(wallet_trades.sort_values("timestamp_dt", ascending=False)[trade_cols].head(500), "Selected wallet trades", height=380)


def _render_universe_alpha_readiness(metadata: dict[str, Any]) -> None:
    blockers = [
        "no BBO coverage",
        "no valid markouts",
        "no executable markout",
        "no delay/slippage controls",
        "no control group",
    ]
    badge_html = " ".join(status_badge(f"Gate {idx}", "warning" if idx == 0 else "neutral") for idx in range(5))
    blocker_html = " ".join(status_badge(blocker, "danger") for blocker in blockers)
    st.markdown(
        "\n".join(
            [
                '<div class="sw-gate-panel">',
                '<div class="eyebrow">Alpha readiness / research gate</div>',
                '<div class="gate-value">Gate 0</div>',
                '<div class="summary">Current universe-scale artifacts are descriptive wallet-level flow only. Next action: prospective BBO capture before any valid markout or stronger research claim.</div>',
                f'<div class="sw-badge-row">{badge_html}</div>',
                f'<div class="sw-badge-row">{blocker_html}</div>',
                "</div>",
            ]
        ),
        unsafe_allow_html=True,
    )


def _render_markets(artifacts: dict[str, Any], filtered: dict[str, pd.DataFrame], filters: dict[str, Any]) -> None:
    st.subheader("Markets")
    st.caption("Market/condition view over local artifacts. Wallet-level flow only; not identity attribution and not execution guidance.")

    metadata = artifacts.get("metadata_json") if isinstance(artifacts.get("metadata_json"), dict) else {}
    condition = filters.get("condition_id")
    c1, c2, c3 = st.columns(3)
    with c1:
        metric_card(st, "Selected condition", short_addr(condition if condition != ALL_CONDITIONS else metadata.get("condition_id", "all")), "condition_id selector")
    with c2:
        metric_card(st, "Selected wallets", format_int(filtered["profiles_df"].get("proxy_wallet", pd.Series(dtype=str)).nunique()), "profiles after filters")
    with c3:
        metric_card(st, "Outcomes", format_int(_unique_count(filtered["positions_df"], "outcome")), "position outcomes")

    positions = filtered["positions_df"]
    trades = filtered["trades_df"]
    profiles = filtered["profiles_df"]

    if not positions.empty and "outcome" in positions.columns:
        agg_spec = {column: "sum" for column in ["size", "current_value", "realized_pnl", "total_pnl"] if column in positions.columns}
        if agg_spec:
            by_outcome = positions.groupby("outcome", dropna=False).agg(agg_spec).reset_index()
            st.markdown("#### Position flow by outcome")
            _render_table(by_outcome, "Position flow by outcome")
            y_col = "current_value" if "current_value" in by_outcome.columns else next(iter(agg_spec))
            _bar_chart(by_outcome, x="outcome", y=y_col, title="Current value by outcome", color="outcome")
    else:
        st.info("No positions/outcome data available for this run/filter.")

    if not trades.empty:
        st.markdown("#### Trade flow")
        group_cols = [column for column in ["side", "outcome"] if column in trades.columns]
        if group_cols and "size" in trades.columns:
            trade_flow = trades.groupby(group_cols, dropna=False).agg(trades=("size", "count"), total_size=("size", "sum"), avg_price=("price", "mean") if "price" in trades.columns else ("size", "mean")).reset_index()
            _render_table(trade_flow, "Trade flow by side/outcome")
            _bar_chart(trade_flow, x=group_cols[0], y="total_size", title="Trade size by side/outcome", color=group_cols[-1] if len(group_cols) > 1 else None)
        if filters["show_raw_tables"]:
            _render_table(trades.head(500), "Raw trades")

    if not profiles.empty and filters["show_raw_tables"]:
        _render_table(profiles.head(500), "Raw profiles")


def _render_wallets(artifacts: dict[str, Any], filtered: dict[str, pd.DataFrame], filters: dict[str, Any]) -> None:
    st.subheader("Wallets")
    st.markdown(
        "<div class=\"sw-callout\"><strong>Interpretation warning:</strong> wallet ≠ bot/person. These are wallet-level flow diagnostics and candidate smart wallet profiles, not identity claims.</div>",
        unsafe_allow_html=True,
    )

    profiles = filtered["profiles_df"]
    systematics = filtered.get("systematic_features_df", pd.DataFrame())
    if profiles.empty and systematics.empty:
        st.info("No wallet profiles or systematic behavior features available after filters.")
        return
    if profiles.empty:
        st.info("No wallet profiles available after filters.")
        _render_systematic_behavior(artifacts, filtered, filters)
        return

    sort_key = "realized_pnl" if filters.get("realized_pnl_focus") and "realized_pnl" in profiles.columns else "total_pnl"
    if sort_key not in profiles.columns:
        sort_key = "gross_volume" if "gross_volume" in profiles.columns else profiles.columns[0]
    profiles = profiles.sort_values(sort_key, ascending=False)

    metric_cols = st.columns(4)
    with metric_cols[0]:
        metric_card(st, "Profiles shown", format_int(len(profiles)), "after sidebar filters")
    with metric_cols[1]:
        metric_card(st, "Gross volume", format_money(profiles.get("gross_volume", pd.Series(dtype=float)).sum()), "diagnostic aggregate")
    with metric_cols[2]:
        metric_card(st, "Realized PnL", format_money(profiles.get("realized_pnl", pd.Series(dtype=float)).sum()), "upstream PnL field")
    with metric_cols[3]:
        metric_card(st, "Warnings", format_int(_warning_count(profiles)), "sample/concentration flags")

    profiles_display = _wallet_display(profiles)
    display_cols = [
        "wallet",
        "wallet_activity_score",
        "pnl_quality_score",
        "markout_readiness_score",
        "smart_wallet_candidate",
        "n_trades",
        "gross_volume",
        "realized_pnl",
        "total_pnl",
        "sample_warning",
        "concentration_warning",
        "warnings",
    ]
    display_cols = [column for column in display_cols if column in profiles_display.columns]
    st.caption("Scores are research heuristics for triage/readiness — not alpha scores and not execution signals.")
    _render_table(profiles_display[display_cols].head(200), "Candidate smart wallet profile triage")

    selected_wallet = filters.get("wallet")
    if selected_wallet and selected_wallet != ALL_WALLETS:
        st.markdown(f"#### Wallet detail: `{html.escape(short_addr(selected_wallet))}`")
        _wallet_detail(artifacts, selected_wallet)
    elif {"proxy_wallet", sort_key}.issubset(profiles.columns):
        chart_df = profiles.head(20).copy()
        chart_df["wallet"] = chart_df["proxy_wallet"].map(short_addr)
        _bar_chart(chart_df, x="wallet", y=sort_key, title=f"Top candidate profiles by {sort_key}", color=None)

    _render_systematic_behavior(artifacts, filtered, filters)


def _render_systematic_behavior(artifacts: dict[str, Any], filtered: dict[str, pd.DataFrame], filters: dict[str, Any]) -> None:
    st.markdown("#### Systematic Behavior")
    st.caption("Trade-level systematic wallet behavior heuristics. Labels are candidate behavioral labels, not bot/person identity claims and not tradable alpha.")

    features = filtered.get("systematic_features_df", pd.DataFrame())
    if features.empty:
        st.info("No `smart_wallet_systematic_features.csv` artifact found for this run. Generate it with `pm-sports smart-wallet-systematics --input-dir <run>`.")
        return

    features = features.copy()
    active_threshold = max(5, int(filters.get("min_trades") or 0))
    n_trades = pd.to_numeric(features.get("n_trades", pd.Series([0] * len(features), index=features.index)), errors="coerce").fillna(0)
    repeated = pd.to_numeric(features.get("repeated_size_ratio", pd.Series([0.0] * len(features), index=features.index)), errors="coerce").fillna(0.0)
    interarrival_cv = pd.to_numeric(features.get("interarrival_cv", pd.Series([float("nan")] * len(features), index=features.index)), errors="coerce")
    median_interarrival = pd.to_numeric(features.get("median_interarrival_seconds", pd.Series([float("nan")] * len(features), index=features.index)), errors="coerce")
    n_markets = pd.to_numeric(features.get("n_markets", pd.Series([0] * len(features), index=features.index)), errors="coerce").fillna(0)
    classifications = features.get("classification", pd.Series(["UNKNOWN"] * len(features), index=features.index)).astype(str)

    active_mask = n_trades >= active_threshold
    candidate_mask = classifications.isin({"SYSTEMATIC_TAKER_CANDIDATE", "MARKET_MAKER_LIKE"})
    repeated_mask = active_mask & (repeated >= 0.50)
    regular_mask = active_mask & (interarrival_cv <= 0.50) & (median_interarrival > 0)
    multi_market_mask = active_mask & (n_markets >= 2)

    metric_cols = st.columns(5)
    with metric_cols[0]:
        metric_card(st, "Candidate systematic wallets", format_int(candidate_mask.sum()), "classification triage")
    with metric_cols[1]:
        metric_card(st, "Active wallets", format_int(active_mask.sum()), f"n_trades ≥ {active_threshold}")
    with metric_cols[2]:
        metric_card(st, "Repeated-size candidates", format_int(repeated_mask.sum()), "ratio ≥ 50%")
    with metric_cols[3]:
        metric_card(st, "Regular-timing candidates", format_int(regular_mask.sum()), "CV ≤ 0.50")
    with metric_cols[4]:
        metric_card(st, "Multi-market candidates", format_int(multi_market_mask.sum()), "n_markets ≥ 2")

    raw_trades = _df(artifacts, "trades_df")
    if len(raw_trades) <= 150 or len(features) <= 20:
        st.markdown(
            "<div class=\"sw-callout\"><strong>Low-sample warning:</strong> this run has a small trade/profile sample. Treat systematic wallet behavior labels as triage only; do not infer identity or tradable alpha.</div>",
            unsafe_allow_html=True,
        )

    sort_columns = [column for column in ["systematic_behavior_score", "n_trades", "gross_volume"] if column in features.columns]
    sorted_features = features.sort_values(sort_columns, ascending=[False] * len(sort_columns)) if sort_columns else features
    display = _wallet_display(sorted_features)
    display["warnings"] = _systematic_warning_text(display)
    display_cols = [
        "wallet",
        "classification",
        "systematic_behavior_score",
        "n_trades",
        "gross_volume",
        "repeated_size_ratio",
        "median_interarrival_seconds",
        "interarrival_cv",
        "buy_sell_balance",
        "n_markets",
        "realized_pnl",
        "warnings",
        "low_sample",
        "no_trades_found",
    ]
    display_cols = [column for column in display_cols if column in display.columns]
    _render_table(display[display_cols].head(200), "Systematic wallet behavior features")

    chart_df = features.copy()
    if "proxy_wallet" in chart_df.columns:
        chart_df["wallet"] = chart_df["proxy_wallet"].map(short_addr)
    if {"wallet", "systematic_behavior_score"}.issubset(chart_df.columns):
        _bar_chart(chart_df.sort_values("systematic_behavior_score", ascending=False).head(20), x="wallet", y="systematic_behavior_score", title="Top wallets by systematic behavior score", color="classification" if "classification" in chart_df.columns else None)
    _scatter_chart(chart_df, x="n_trades", y="gross_volume", title="n_trades vs gross_volume", color="classification" if "classification" in chart_df.columns else None)
    _scatter_chart(chart_df, x="n_trades", y="repeated_size_ratio", title="repeated_size_ratio vs n_trades", color="classification" if "classification" in chart_df.columns else None)
    _scatter_chart(chart_df, x="n_trades", y="interarrival_cv", title="interarrival_cv vs n_trades", color="classification" if "classification" in chart_df.columns else None)
    if "buy_sell_balance" in chart_df.columns:
        _hist_chart(chart_df, x="buy_sell_balance", title="Buy/sell balance distribution (signed: buy-heavy positive, sell-heavy negative)")


def _render_markouts(artifacts: dict[str, Any], filtered: dict[str, pd.DataFrame], gate: dict[str, Any], filters: dict[str, Any]) -> None:
    st.subheader("Markouts")
    st.caption("All markout views are diagnostic research only — not proof of tradable alpha and not execution readiness.")

    markouts = filtered["markouts_df"]
    summary = filtered["markout_summary_df"]
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card(st, "Gate", f"Gate {gate['level']}", gate.get("label", ""), badge="not alpha", variant=gate.get("variant", "neutral"))
    with c2:
        metric_card(st, "OK markouts", format_int(gate.get("ok_markouts")), "matched future snapshots")
    with c3:
        metric_card(st, "Rows", format_int(len(markouts)), "horizon-level markout rows")
    with c4:
        metric_card(st, "Missing rate", format_pct(gate.get("missing_markout_rate")), "coverage diagnostic")

    ok_markout_count = int(gate.get("ok_markouts") or 0)
    if ok_markout_count <= 0:
        st.markdown(
            f"<div class=\"sw-callout\"><strong>Markout evidence unavailable:</strong> {html.escape(str(gate.get('blocker') or 'missing OK markouts'))}. Current tables explain markout readiness blockers only; they are not proof of tradable alpha.</div>",
            unsafe_allow_html=True,
        )
    elif gate.get("level", 0) == 0:
        st.warning(f"Markouts are currently blocked/descriptive: {gate.get('blocker') or 'missing OK markouts'}. This is markout readiness evidence, not an alpha conclusion.")

    if not markouts.empty and "match_status" in markouts.columns:
        status_counts = markouts["match_status"].fillna("UNKNOWN").astype(str).value_counts().reset_index()
        status_counts.columns = ["match_status", "rows"]
        st.markdown("#### Match status distribution")
        _render_table(status_counts, "Markout match statuses")
        _bar_chart(status_counts, x="match_status", y="rows", title="Markout match statuses (not proof of tradable alpha)", color="match_status")

    if not summary.empty:
        st.markdown("#### Wallet markout summary")
        summary_display = _wallet_display(summary)
        cols = [
            "wallet",
            "n_trades",
            "n_marked_trades",
            "n_missing_markouts",
            "gross_volume",
            "hit_rate_300s",
            "volume_weighted_markout_300s",
            "notional_markout_300s",
            "markout_score",
            "warnings",
        ]
        cols = [column for column in cols if column in summary_display.columns]
        _render_table(summary_display[cols].head(200), "Wallet markout summaries")
    else:
        st.info("No markout summary artifact found.")

    if not markouts.empty and "match_status" in markouts.columns:
        ok_markouts = markouts[markouts["match_status"].astype(str).str.upper().eq("OK")]
    else:
        ok_markouts = pd.DataFrame()
    if ok_markout_count <= 0:
        st.info("Markout evidence unavailable: no OK rows, so signed-markout charts are intentionally hidden.")
    elif not ok_markouts.empty and "signed_markout" in ok_markouts.columns:
        _hist_chart(ok_markouts, x="signed_markout", title="Signed diagnostic markout distribution — not proof of tradable alpha")
    elif not markouts.empty:
        st.caption("No OK markouts available for a signed markout distribution.")

    if filters["show_raw_tables"] and not markouts.empty:
        _render_table(markouts.head(1000), "Raw markout rows")


def _render_snapshot_coverage(artifacts: dict[str, Any]) -> None:
    st.subheader("Snapshot Coverage")
    st.caption("Coverage checks local snapshot files against trade assets/windows. No network collection is triggered here.")

    coverage = artifacts.get("snapshot_coverage_json") if isinstance(artifacts.get("snapshot_coverage_json"), dict) else {}
    coverage_df = _df(artifacts, "snapshot_coverage_df")
    required_assets = _df(artifacts, "required_assets_df")
    required_windows = _df(artifacts, "required_windows_df")

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card(st, "Trade assets", format_int(coverage.get("n_unique_trade_assets")), "required by trades")
    with c2:
        metric_card(st, "Snapshot assets", format_int(coverage.get("n_unique_snapshot_assets")), "loaded locally")
    with c3:
        metric_card(st, "Intersection", format_int(coverage.get("asset_intersection_count")), "required for markouts")
    with c4:
        action = str(coverage.get("recommended_next_action") or "")
        metric_card(st, "Next action", short_addr(action, prefix=18, suffix=10), "research collection plan")

    action = str(coverage.get("recommended_next_action") or "COLLECT_SNAPSHOTS_FOR_REQUIRED_ASSETS")
    st.markdown(
        f"<div class=\"sw-action\"><strong>Recommended next action:</strong> <code>{html.escape(action)}</code><br><span class=\"small-muted\">Collect local snapshots for the exact required trade asset IDs and windows before treating markout readiness as available.</span></div>",
        unsafe_allow_html=True,
    )

    failure = coverage.get("likely_failure_reason") or ""
    if failure:
        variant = "danger" if str(failure).upper() == "NO_ASSET_INTERSECTION" else "warning"
        st.markdown(status_badge(f"Likely failure: {failure}", variant), unsafe_allow_html=True)

    time_cols = [
        "trade_time_min",
        "trade_time_max",
        "snapshot_time_min",
        "snapshot_time_max",
        "timestamp_overlap",
        "trade_window_vs_snapshot_window",
    ]
    time_payload = {column: coverage.get(column, "") for column in time_cols if coverage.get(column, "") != ""}
    if time_payload:
        st.markdown("#### Time windows")
        _render_table(pd.DataFrame([time_payload]), "Trade vs local snapshot windows")
        _render_snapshot_timeline(coverage)

    if not required_assets.empty:
        st.markdown("#### Required assets")
        _render_table(required_assets, "Required snapshot assets", height=180)
    else:
        st.info("No required asset artifact found.")

    if not required_windows.empty:
        st.markdown("#### Required windows")
        window_cols = [
            "asset",
            "outcome",
            "n_trades",
            "required_start_ts",
            "required_end_ts",
            "local_start_ts",
            "local_end_ts",
            "has_snapshot_coverage",
            "has_time_overlap",
            "gross_volume",
        ]
        window_cols = [column for column in window_cols if column in required_windows.columns]
        _render_table(required_windows[window_cols] if window_cols else required_windows, "Required/local snapshot windows", height=240)

    if not coverage_df.empty:
        with st.expander("Raw one-row coverage diagnostic"):
            _render_table(coverage_df, "Raw coverage diagnostic")

    plan_md = artifacts.get("snapshot_collection_plan_md") or ""
    if plan_md:
        with st.expander("Snapshot collection plan", expanded=False):
            st.markdown(plan_md)


def _render_batch(batch_artifacts: dict[str, Any], controls: dict[str, Any]) -> None:
    st.subheader("Batch")
    batch_dir = controls.get("batch_dir")
    st.caption(f"Selected batch: `{_display_path(batch_dir) if batch_dir else 'none'}`")
    if not batch_artifacts:
        st.info("No batch folder selected/found.")
        return

    summary = _df(batch_artifacts, "batch_summary_df")
    if summary.empty:
        st.warning("Batch summary artifact is missing or empty.")
        return

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card(st, "Conditions", format_int(len(summary)), "batch rows")
    with c2:
        metric_card(st, "OK statuses", format_int((summary.get("status", pd.Series(dtype=str)).astype(str).str.upper() == "OK").sum()), "collection status")
    with c3:
        metric_card(st, "OK markouts", format_int(summary.get("ok_markouts", pd.Series(dtype=float)).sum()), "diagnostic matches")
    with c4:
        no_intersection = (summary.get("likely_failure_reason", pd.Series(dtype=str)).astype(str).str.upper() == "NO_ASSET_INTERSECTION").sum()
        metric_card(st, "NO_ASSET_INTERSECTION", format_int(no_intersection), "main blocker count")

    if "likely_failure_reason" in summary.columns:
        failures = summary["likely_failure_reason"].fillna("UNKNOWN").astype(str).replace("", "UNKNOWN").value_counts().reset_index()
        failures.columns = ["likely_failure_reason", "conditions"]
        _bar_chart(failures, x="likely_failure_reason", y="conditions", title="Batch blockers / failure reasons", color="likely_failure_reason")

    _render_table(summary, "Batch summary")

    conclusions = batch_artifacts.get("research_conclusions_md") or ""
    if conclusions:
        with st.expander("Research conclusions", expanded=False):
            st.markdown(conclusions)


def _render_reports(artifacts: dict[str, Any], batch_artifacts: dict[str, Any], controls: dict[str, Any]) -> None:
    st.subheader("Reports")
    st.caption("Rendered from local Markdown reports. These reports are read-only in the dashboard.")

    report_items = [
        ("Run report", artifacts.get("report_md") or ""),
        ("Markout report — not proof of tradable alpha", artifacts.get("markout_report_md") or ""),
        ("Systematic behavior report — not identity or alpha proof", artifacts.get("systematic_report_md") or ""),
        ("Snapshot coverage report", artifacts.get("snapshot_coverage_report_md") or ""),
        ("Snapshot collection plan", artifacts.get("snapshot_collection_plan_md") or ""),
        ("Batch report", batch_artifacts.get("batch_report_md") if batch_artifacts else ""),
        ("Batch research conclusions", batch_artifacts.get("research_conclusions_md") if batch_artifacts else ""),
    ]

    base_dir = controls.get("base_dir")
    if base_dir:
        for path_str in _cached_assessment_reports(str(base_dir)):
            path = Path(path_str)
            report_items.append((f"Assessment: {path.name}", _cached_read_markdown(path_str)))

    for title, body in report_items:
        if body:
            with st.expander(title, expanded=False):
                st.markdown(body)

    if not any(body for _, body in report_items):
        st.info("No Markdown reports found for the selected artifacts.")


def _render_safety_callout() -> None:
    st.markdown(
        "<div class=\"sw-note\"><strong>Safety boundary:</strong> local dashboard only. Reads local reports/CSV/JSON/MD by default. No authenticated endpoints, private keys, signing, orders, cancellations, broker, execution, paper/live trading, or copy-trading.</div>",
        unsafe_allow_html=True,
    )


def _filtered_frames(artifacts: dict[str, Any], profiles_scored: pd.DataFrame, filters: dict[str, Any]) -> dict[str, pd.DataFrame]:
    frames = {
        "positions_df": _df(artifacts, "positions_df"),
        "trades_df": _df(artifacts, "trades_df"),
        "profiles_df": profiles_scored,
        "systematic_features_df": _df(artifacts, "systematic_features_df"),
        "markouts_df": _df(artifacts, "markouts_df"),
        "markout_summary_df": _df(artifacts, "markout_summary_df"),
    }
    condition_id = filters.get("condition_id")
    wallet = filters.get("wallet")
    for key, frame in list(frames.items()):
        filtered = frame.copy()
        if condition_id and condition_id != ALL_CONDITIONS and "condition_id" in filtered.columns:
            filtered = filtered[filtered["condition_id"].astype(str) == str(condition_id)]
        if wallet and wallet != ALL_WALLETS and "proxy_wallet" in filtered.columns:
            filtered = filtered[filtered["proxy_wallet"].astype(str) == str(wallet)]
        frames[key] = filtered

    profiles = frames["profiles_df"].copy()
    if not profiles.empty:
        if "n_trades" in profiles.columns:
            profiles = profiles[pd.to_numeric(profiles["n_trades"], errors="coerce").fillna(0) >= filters["min_trades"]]
        if "gross_volume" in profiles.columns:
            profiles = profiles[pd.to_numeric(profiles["gross_volume"], errors="coerce").fillna(0) >= filters["min_gross_volume"]]
        if "realized_pnl" in profiles.columns:
            profiles = profiles[pd.to_numeric(profiles["realized_pnl"], errors="coerce").fillna(0) >= filters["min_realized_pnl"]]
        if "total_pnl" in profiles.columns:
            profiles = profiles[pd.to_numeric(profiles["total_pnl"], errors="coerce").fillna(0) >= filters["min_total_pnl"]]
        if filters.get("show_warnings_only"):
            profiles = profiles[_warning_mask(profiles)]
        if filters.get("hide_low_sample_wallets"):
            profiles = profiles[~_low_sample_mask(profiles)]
    frames["profiles_df"] = profiles
    return frames


def _wallet_detail(artifacts: dict[str, Any], selected_wallet: str) -> None:
    for title, key, cols in [
        ("Profile", "profiles_df", []),
        ("Systematic behavior", "systematic_features_df", ["classification", "systematic_behavior_score", "n_trades", "gross_volume", "repeated_size_ratio", "median_interarrival_seconds", "interarrival_cv", "buy_sell_balance", "n_markets", "low_sample", "no_trades_found"]),
        ("Positions", "positions_df", ["asset", "outcome", "size", "current_value", "realized_pnl", "total_pnl"]),
        ("Trades", "trades_df", ["timestamp", "side", "outcome", "size", "price", "asset", "transaction_hash"]),
        ("Markout summary — not proof of tradable alpha", "markout_summary_df", ["n_trades", "n_marked_trades", "hit_rate_300s", "volume_weighted_markout_300s", "markout_score", "warnings"]),
    ]:
        frame = _df(artifacts, key)
        if frame.empty or "proxy_wallet" not in frame.columns:
            continue
        wallet_frame = frame[frame["proxy_wallet"].astype(str) == str(selected_wallet)]
        if wallet_frame.empty:
            continue
        if cols:
            cols = [column for column in ["proxy_wallet", *cols] if column in wallet_frame.columns]
            wallet_frame = wallet_frame[cols]
        st.markdown(f"##### {title}")
        _render_table(wallet_frame.head(300), title)


def _condition_options(artifacts: dict[str, Any]) -> list[str]:
    values: set[str] = set()
    metadata = artifacts.get("metadata_json") if isinstance(artifacts.get("metadata_json"), dict) else {}
    if metadata.get("condition_id"):
        values.add(str(metadata["condition_id"]))
    for key in ["positions_df", "trades_df", "profiles_df", "systematic_features_df", "markouts_df", "markout_summary_df"]:
        frame = _df(artifacts, key)
        if not frame.empty and "condition_id" in frame.columns:
            values.update(str(item) for item in frame["condition_id"].dropna().unique() if str(item).strip())
    return [ALL_CONDITIONS, *sorted(values)]


def _wallet_options(artifacts: dict[str, Any], condition_id: str) -> list[str]:
    values: set[str] = set()
    for key in ["profiles_df", "systematic_features_df", "positions_df", "trades_df", "markout_summary_df"]:
        frame = _df(artifacts, key)
        if frame.empty or "proxy_wallet" not in frame.columns:
            continue
        if condition_id != ALL_CONDITIONS and "condition_id" in frame.columns:
            frame = frame[frame["condition_id"].astype(str) == str(condition_id)]
        values.update(str(item) for item in frame["proxy_wallet"].dropna().unique() if str(item).strip())
    return [ALL_WALLETS, *sorted(values)]


def _select_path(label: str, paths: list[Path], *, preferred_name: str, empty_label: str) -> Path | None:
    if not paths:
        st.selectbox(label, [empty_label], disabled=True)
        return None
    index = next((i for i, path in enumerate(paths) if path.name == preferred_name), 0)
    selected = st.selectbox(label, paths, index=index, format_func=lambda path: _display_path(path))
    return selected


def _resolve_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (PROJECT_ROOT / path).resolve()


def _display_path(path: Path | str | None) -> str:
    if path is None:
        return ""
    path_obj = Path(path)
    try:
        return str(path_obj.resolve().relative_to(PROJECT_ROOT))
    except (ValueError, OSError):
        return str(path_obj)


def _df(artifacts: dict[str, Any], key: str) -> pd.DataFrame:
    value = artifacts.get(key)
    return value if isinstance(value, pd.DataFrame) else pd.DataFrame()


def _render_gate_panel(gate: dict[str, Any]) -> None:
    blocker = str(gate.get("blocker") or "").strip()
    blocker_badges = " ".join(
        status_badge(part.strip(), "danger" if part.strip() in {"NO_ASSET_INTERSECTION", "NO_OK_MARKOUTS"} else "warning")
        for part in blocker.split(";")
        if part.strip()
    )
    action = str(gate.get("recommended_next_action") or "").strip()
    action_badge = status_badge(action, "info") if action else ""
    badges = " ".join(part for part in [status_badge(gate.get("label", "descriptive"), gate.get("variant", "neutral")), action_badge, blocker_badges] if part)
    st.markdown(
        "\n".join(
            [
                '<div class="sw-gate-panel">',
                '<div class="eyebrow">Research gate</div>',
                f'<div class="gate-value">Gate {html.escape(str(gate.get("level", 0)))}</div>',
                f'<div class="summary">{html.escape(str(gate.get("summary") or ""))}</div>',
                f'<div class="sw-badge-row">{badges}</div>' if badges else "",
                "</div>",
            ]
        ),
        unsafe_allow_html=True,
    )


def _wallet_display(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    display = frame.copy()
    if "proxy_wallet" in display.columns:
        display.insert(0, "wallet", display["proxy_wallet"].map(short_addr))
    warning_text = _combined_warnings(display)
    if warning_text is not None:
        display["warnings"] = warning_text
    return display


def _combined_warnings(frame: pd.DataFrame) -> pd.Series | None:
    warning_columns = [column for column in ["warnings", "sample_warning", "concentration_warning", "warning"] if column in frame.columns]
    if not warning_columns:
        return None

    def combine(row: pd.Series) -> str:
        parts = []
        for column in warning_columns:
            value = row.get(column)
            try:
                missing = bool(pd.isna(value))
            except (TypeError, ValueError):
                missing = False
            text = "" if missing else str(value).strip()
            if text and text.lower() not in {"nan", "none"} and text not in parts:
                parts.append(text)
        return "; ".join(parts)

    return frame[warning_columns].apply(combine, axis=1)


def _systematic_warning_text(frame: pd.DataFrame) -> pd.Series:
    if frame.empty:
        return pd.Series(dtype=str)

    def combine(row: pd.Series) -> str:
        parts: list[str] = []
        for column, label in [("no_trades_found", "NO_TRADES_FOUND"), ("low_sample", "LOW_SAMPLE")]:
            if column in row.index and _truthy(row.get(column)):
                parts.append(label)
        for column in ["warnings", "sample_warning", "concentration_warning"]:
            if column not in row.index:
                continue
            value = row.get(column)
            try:
                missing = bool(pd.isna(value))
            except (TypeError, ValueError):
                missing = False
            text = "" if missing else str(value).strip()
            if text and text.lower() not in {"nan", "none"} and text not in parts:
                parts.append(text)
        return "; ".join(parts)

    return frame.apply(combine, axis=1)


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def _render_table(frame: pd.DataFrame, label: str, *, height: int | None = None) -> None:
    if frame.empty:
        st.info(f"{label}: no rows available.")
        return
    safe_dataframe(frame, title=label, height=height, column_config=_column_config(frame))


def _column_config(frame: pd.DataFrame) -> dict[str, Any] | None:
    if frame.empty or not hasattr(st, "column_config"):
        return None
    money_cols = {
        "cash_pnl",
        "current_value",
        "gross_volume",
        "notional_markout",
        "notional_markout_300s",
        "realized_pnl",
        "total_pnl",
        "total_bought",
        "total_buy_size",
        "total_sell_size",
        "total_trade_size",
        "total_size",
    }
    int_cols = {
        "asset_intersection_count",
        "buy_trades",
        "compatible_snapshots",
        "conditions",
        "files_loaded_count",
        "n_marked_trades",
        "n_marked_trades_300s",
        "n_missing_markouts",
        "n_assets",
        "n_markets",
        "n_outcomes",
        "n_snapshots",
        "n_trades",
        "n_unique_snapshot_assets",
        "n_unique_trade_assets",
        "ok_markouts",
        "positions",
        "profiles",
        "required_assets_count",
        "rows",
        "sell_trades",
        "snapshots_for_condition_count",
        "trades",
        "unique_price_levels",
    }
    price_cols = {"avg_price", "curr_price", "future_best_ask", "future_best_bid", "future_mid", "future_spread", "price", "price_band_max", "price_band_min", "price_band_width", "trade_price", "vwap_buy", "vwap_sell"}
    score_cols = {"buy_sell_balance", "dominant_side_ratio", "hit_rate_300s", "interarrival_cv", "markout_readiness_score", "markout_score", "markout_score_300s", "pnl_per_gross_volume", "pnl_quality_score", "repeated_size_ratio", "systematic_behavior_score", "trade_size_cv", "wallet_activity_score"}
    config: dict[str, Any] = {}
    for column in frame.columns:
        normalized = str(column).strip().lower()
        if normalized in money_cols:
            config[column] = st.column_config.NumberColumn(_pretty_label(column), format="$%.2f")
        elif normalized in int_cols:
            config[column] = st.column_config.NumberColumn(_pretty_label(column), format="%d")
        elif normalized in price_cols:
            config[column] = st.column_config.NumberColumn(_pretty_label(column), format="%.4f")
        elif normalized in score_cols:
            config[column] = st.column_config.NumberColumn(_pretty_label(column), format="%.2f")
    return config or None


def _pretty_label(column: Any) -> str:
    return str(column).replace("_", " ").title()


def _render_snapshot_timeline(coverage: dict[str, Any]) -> None:
    rows = []
    for label, start_key, end_key in [
        ("Trade window", "trade_time_min", "trade_time_max"),
        ("Local snapshot window", "snapshot_time_min", "snapshot_time_max"),
        ("Condition snapshot window", "snapshot_condition_time_min", "snapshot_condition_time_max"),
    ]:
        start = pd.to_datetime(coverage.get(start_key), errors="coerce", utc=True)
        end = pd.to_datetime(coverage.get(end_key), errors="coerce", utc=True)
        if pd.notna(start) and pd.notna(end):
            rows.append({"window": label, "start": start, "end": end})
    timeline = pd.DataFrame(rows)
    if timeline.empty:
        return
    st.markdown("#### Local vs required time window")
    if px is not None:
        fig = px.timeline(timeline, x_start="start", x_end="end", y="window", color="window", title="Coverage timeline", template="plotly_dark")
        fig.update_yaxes(autorange="reversed")
        fig.update_layout(margin=dict(l=8, r=8, t=48, b=8), legend_title_text="", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
        st.plotly_chart(fig, use_container_width=True)
        return
    _render_table(timeline, "Coverage timeline")


def _bar_chart(frame: pd.DataFrame, *, x: str, y: str, title: str, color: str | None = None) -> None:
    if frame.empty or x not in frame.columns or y not in frame.columns:
        st.caption(f"{title}: insufficient data.")
        return
    if px is not None:
        fig = px.bar(frame, x=x, y=y, color=color, title=title, template="plotly_dark")
        fig.update_layout(margin=dict(l=8, r=8, t=48, b=8), legend_title_text="", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
        st.plotly_chart(fig, use_container_width=True)
        return
    st.caption("Plotly not installed; using Streamlit native chart fallback.")
    st.bar_chart(frame.set_index(x)[y])


def _scatter_chart(frame: pd.DataFrame, *, x: str, y: str, title: str, color: str | None = None) -> None:
    if frame.empty or x not in frame.columns or y not in frame.columns:
        st.caption(f"{title}: insufficient data.")
        return
    chart = frame.copy()
    chart[x] = pd.to_numeric(chart[x], errors="coerce")
    chart[y] = pd.to_numeric(chart[y], errors="coerce")
    chart = chart.dropna(subset=[x, y])
    if chart.empty:
        st.caption(f"{title}: insufficient numeric data.")
        return
    if px is not None:
        hover = [column for column in ["wallet", "proxy_wallet", "classification", "systematic_behavior_score"] if column in chart.columns]
        fig = px.scatter(chart, x=x, y=y, color=color if color in chart.columns else None, hover_data=hover, title=title, template="plotly_dark")
        fig.update_layout(margin=dict(l=8, r=8, t=48, b=8), legend_title_text="", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
        st.plotly_chart(fig, use_container_width=True)
        return
    st.caption("Plotly not installed; using Streamlit native scatter fallback.")
    st.scatter_chart(chart[[x, y]])


def _hist_chart(frame: pd.DataFrame, *, x: str, title: str) -> None:
    if frame.empty or x not in frame.columns:
        st.caption(f"{title}: insufficient data.")
        return
    if px is not None:
        fig = px.histogram(frame, x=x, title=title, template="plotly_dark")
        fig.update_layout(margin=dict(l=8, r=8, t=48, b=8), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
        st.plotly_chart(fig, use_container_width=True)
        return
    st.caption("Plotly not installed; using Streamlit native chart fallback.")
    st.bar_chart(pd.to_numeric(frame[x], errors="coerce").dropna())


def _status_count(frame: pd.DataFrame, statuses: set[str]) -> int:
    if frame.empty or "status" not in frame.columns:
        return 0
    normalized = frame["status"].fillna("").astype(str).str.lower()
    return int(normalized.isin({status.lower() for status in statuses}).sum())


def _universe_active_counts(wallet_features: pd.DataFrame, metadata: dict[str, Any]) -> dict[int, int]:
    counts: dict[int, int] = {}
    trades = pd.to_numeric(wallet_features.get("total_trades", pd.Series(dtype=float)), errors="coerce").fillna(0) if not wallet_features.empty else pd.Series(dtype=float)
    for threshold in [5, 10, 25, 50, 100]:
        metadata_key = f"active_wallets_ge_{threshold}"
        counts[threshold] = int(metadata.get(metadata_key) or ((trades >= threshold).sum() if len(trades) else 0))
    return counts


def _value_counts(frame: pd.DataFrame, column: str, fallback: Any = None) -> dict[str, int]:
    if not frame.empty and column in frame.columns:
        return {str(key): int(value) for key, value in frame[column].fillna("UNKNOWN").astype(str).value_counts().sort_index().items()}
    if isinstance(fallback, dict):
        return {str(key): int(value) for key, value in fallback.items()}
    return {}


def _non_empty_values(frame: pd.DataFrame, column: str) -> list[str]:
    if frame.empty or column not in frame.columns:
        return []
    return [str(value).strip() for value in frame[column].dropna().tolist() if str(value).strip()]


def _parse_timestamp_series(values: pd.Series) -> pd.Series:
    series = pd.Series(values, dtype="object").dropna()
    if series.empty:
        return pd.Series(dtype="datetime64[ns, UTC]")
    numeric = pd.to_numeric(series, errors="coerce")
    if float(numeric.notna().mean()) >= 0.80:
        median_abs = float(numeric.dropna().abs().median()) if numeric.notna().any() else 0.0
        if 1_000_000_000 <= median_abs < 100_000_000_000:
            return pd.to_datetime(numeric, errors="coerce", utc=True, unit="s")
        if 1_000_000_000_000 <= median_abs < 100_000_000_000_000:
            return pd.to_datetime(numeric, errors="coerce", utc=True, unit="ms")
    try:
        return pd.to_datetime(values, errors="coerce", utc=True, format="mixed")
    except TypeError:
        return pd.to_datetime(values, errors="coerce", utc=True)


def _unique_count(frame: pd.DataFrame, column: str) -> int:
    if frame.empty or column not in frame.columns:
        return 0
    return int(frame[column].dropna().nunique())


def _warning_count(frame: pd.DataFrame) -> int:
    if frame.empty:
        return 0
    return int(_warning_mask(frame).sum())


def _warning_mask(frame: pd.DataFrame) -> pd.Series:
    masks = []
    for column in ["sample_warning", "concentration_warning", "warnings"]:
        if column in frame.columns:
            masks.append(frame[column].fillna("").astype(str).str.strip().ne(""))
    if not masks:
        return pd.Series([False] * len(frame), index=frame.index)
    result = masks[0]
    for mask in masks[1:]:
        result = result | mask
    return result


def _low_sample_mask(frame: pd.DataFrame) -> pd.Series:
    if "sample_warning" in frame.columns:
        return frame["sample_warning"].fillna("").astype(str).str.contains("LOW_SAMPLE|NO_TRADES_FOUND", case=False, regex=True)
    if "n_trades" in frame.columns:
        return pd.to_numeric(frame["n_trades"], errors="coerce").fillna(0) < 3
    return pd.Series([False] * len(frame), index=frame.index)


if __name__ == "__main__":
    main()
