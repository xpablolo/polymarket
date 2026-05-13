from __future__ import annotations

import importlib.util
import json
import logging
import socket
import sys
import urllib.request
from collections import Counter
from pathlib import Path

from pm_sports.research.crypto_5m.overreaction import SignalMarkoutTracker
from pm_sports.research.crypto_5m.rtds import RTDSCollector
from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, MarketSnapshot, NormalizedOrderBook, OverreactionSignal

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "watch_crypto_5m_overreaction_live.py"
spec = importlib.util.spec_from_file_location("watch_crypto_5m_overreaction_live", SCRIPT_PATH)
watch = importlib.util.module_from_spec(spec)
sys.modules["watch_crypto_5m_overreaction_live"] = watch
assert spec.loader is not None
spec.loader.exec_module(watch)


def ob(token: str, bid: float | None, ask: float | None, bid_size: float = 10, ask_size: float = 10) -> NormalizedOrderBook:
    return NormalizedOrderBook(
        token,
        best_bid=bid,
        best_ask=ask,
        mid=(bid + ask) / 2 if bid is not None and ask is not None else None,
        spread=(ask - bid) if bid is not None and ask is not None else None,
        top_bid_size=bid_size,
        top_ask_size=ask_size,
    )


def window(start_ts: int = 1000, warnings: list[str] | None = None) -> BTC5MMarketWindow:
    return BTC5MMarketWindow(
        event_slug="btc-updown-5m-1000",
        market_slug="btc-updown-5m-1000",
        condition_id="0xcond",
        start_ts=start_ts,
        end_ts=start_ts + 300,
        up_token_id="UPTOKEN",
        down_token_id="DOWNTOKEN",
        warnings=list(warnings or []),
    )


def snapshot(ts_ms: int = 1_012_000) -> MarketSnapshot:
    return MarketSnapshot(
        "btc-updown-5m-1000",
        "btc-updown-5m-1000",
        "0xcond",
        ts_ms,
        ob("UPTOKEN", 0.82, 0.84),
        ob("DOWNTOKEN", 0.18, 0.22),
        synthetic_mid_sum=1.03,
        chainlink_btc=100_100,
        chainlink_ts_source=ts_ms - 1_000,
        binance_btc=100_120,
        binance_ts_source=ts_ms - 800,
        price_to_beat=100_000,
        price_to_beat_status="valid_k",
        btc_distance_bps=10.0,
    )




def modern_dashboard_html() -> str:
    return "<html><body>Sim Paper PnL BTC vs Price to Beat Strategy × Exit Policy Final Sim PnL</body></html>"


def signal() -> OverreactionSignal:
    return OverreactionSignal(
        "sig1",
        "btc-updown-5m-1000",
        "btc-updown-5m-1000",
        "0xcond",
        1_012_000,
        12,
        288,
        "Up",
        "UPTOKEN",
        0.83,
        "Down",
        "DOWNTOKEN",
        0.18,
        0.22,
        0.20,
        0.04,
        10,
        0.83,
        0.20,
        k_price=100_000,
        btc_price=100_100,
        btc_distance_bps=10.0,
    )


class KDiag:
    k_status = "valid_k"
    valid_k = True
    price_to_beat = 100_000
    k_source_ts_ms = 1_000_000


def compact_block(state: watch.LiveWatchState | None = None, cfg: watch.LiveWatchConfig | None = None) -> str:
    snap = snapshot()
    win = window()
    if state is None:
        state = watch.LiveWatchState(windows=[win], snapshots=[snap])
    return watch.format_live_block(cfg or watch.LiveWatchConfig(terminal_mode="compact"), win, snap, KDiag(), RTDSCollector(), state)


def test_compact_terminal_block_does_not_include_raw_warning_lines() -> None:
    gamma_warning = "using slug-implied 300s window because parsed Gamma duration was not approximately 300s"
    state = watch.LiveWatchState(windows=[window(warnings=[gamma_warning])], snapshots=[snapshot()], warning_counts=Counter({gamma_warning: 4}))
    block = compact_block(state)
    assert "WARNING:" not in block
    assert "BTC5M discovery warning" not in block
    assert "using slug-implied 300s" not in block
    assert "Warnings counted: 4" in block


def test_compact_terminal_block_includes_window_k_btc_books_thresholds_signals() -> None:
    block = compact_block()
    assert "BTC 5m Overreaction Monitor | RESEARCH ONLY" in block
    assert "Window" in block and "btc-updown-5m-1000" in block
    assert "K: 100000.00" in block
    assert "Chainlink BTC: 100100.00" in block
    assert "Polymarket table" in block
    assert "Early thresholds first 60s" in block
    assert "Official signal gate" in block
    assert "Signals/Active markouts" in block


def test_compact_terminal_block_does_not_include_condition_or_token_ids_every_refresh() -> None:
    block = compact_block()
    assert "conditionId" not in block
    assert "0xcond" not in block
    assert "UPTOKEN" not in block
    assert "DOWNTOKEN" not in block


def test_signal_alert_text_includes_required_research_fields() -> None:
    text = "\n".join(watch.format_signal_alert(signal()))
    assert "OFFICIAL SIGNAL ALERT" in text
    assert "Window: btc-updown-5m-1000" in text
    assert "At/Remaining: +12s / 288s" in text
    assert "Favored/Underdog: Up mid=0.830 / Down" in text
    assert "K: 100000.00" in text
    assert "Chainlink BTC: 100100.00" in text
    assert "BTC distance: 10.00 bps" in text
    assert "Tracking underdog recovery now." in text


def test_signal_alert_is_printed_only_once_per_signal(capsys) -> None:
    state = watch.LiveWatchState()
    sig = signal()
    assert watch.emit_signal_alert_once(sig, state) is True
    assert watch.emit_signal_alert_once(sig, state) is False
    out = capsys.readouterr().out
    assert out.count("OFFICIAL SIGNAL ALERT") == 1
    assert out.count("Tracking underdog recovery now.") == 1


def test_active_signal_markout_updates_recovery_flags_correctly() -> None:
    state = watch.LiveWatchState()
    sig = signal()
    state.active_trackers.append(SignalMarkoutTracker(sig, window_end_ts=1300))
    watch.update_active_markouts(state, MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.80, 0.82), ob("DOWNTOKEN", 0.24, 0.26)))
    watch.update_active_markouts(state, MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 10_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.31, 0.33)))
    markout = state.markouts[0]
    assert markout.bid_after_5s == 0.24
    assert markout.bid_after_10s == 0.31
    assert markout.recovered_05 is True
    assert markout.recovered_10 is True
    assert markout.reached_30 is True
    text = watch.format_active_markouts(state.markouts)
    assert "behavioral recovery markout" in text
    assert "recovery +5c=yes" in text
    assert "PnL" not in text


def test_near_miss_visibility_shows_max_thresholds_and_zero_signal_reason() -> None:
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()])
    block = compact_block(state)
    assert "Near miss: max favored first 60s=0.830" in block
    assert "closest thresholds crossed=>=0.70, >=0.75, >=0.80" in block
    assert "zero-signal reason=" in block


def test_known_gamma_duration_warning_collapses_into_one_data_note(capsys) -> None:
    win = window(warnings=[
        "window duration is 86400s, expected approximately 300s",
        "using slug-implied 300s window because parsed Gamma duration was not approximately 300s",
    ])
    state = watch.LiveWatchState(windows=[win])
    assert watch.emit_data_note_once(win, state) is True
    assert watch.emit_data_note_once(win, state) is False
    out = capsys.readouterr().out
    assert out.count(watch.DATA_NOTE_GAMMA_DURATION) == 1
    assert watch.display_warning_key(win.warnings[1]) == "gamma_duration_inconsistent_handled"


def test_show_warnings_includes_warning_summary(capsys) -> None:
    cfg = watch.LiveWatchConfig(show_warnings=True, warnings_summary_every_seconds=60)
    state = watch.LiveWatchState(warning_counts=Counter({"demo warning": 2}))
    assert watch.maybe_print_warning_summary(cfg, state, now_monotonic=10.0) is True
    assert watch.maybe_print_warning_summary(cfg, state, now_monotonic=20.0) is False
    assert "Warning summary: 2 counted" in capsys.readouterr().out


def test_show_raw_logs_does_not_suppress_orderbook_logger() -> None:
    watch.configure_logging(watch.LiveWatchConfig(show_raw_logs=False))
    assert logging.getLogger(watch.ORDERBOOK_LOGGER_NAME).disabled is True
    watch.configure_logging(watch.LiveWatchConfig(show_raw_logs=True))
    logger = logging.getLogger(watch.ORDERBOOK_LOGGER_NAME)
    assert logger.disabled is False
    assert logger.propagate is True


def test_live_state_json_serializes_expected_fields(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True)
    win = window()
    snap = snapshot()
    sig = signal()
    state = watch.LiveWatchState(windows=[win], snapshots=[snap], signals=[sig], warning_counts=Counter({"demo warning": 1}))
    state.active_trackers.append(SignalMarkoutTracker(sig, window_end_ts=1300))
    watch.update_active_markouts(state, snap)
    assert watch.maybe_write_live_state(cfg, win, snap, KDiag(), RTDSCollector(), state) is True
    live_state = json.loads((tmp_path / "live_state.json").read_text(encoding="utf-8"))
    assert live_state["research_only"] is True
    assert live_state["window"]["market_slug"] == "btc-updown-5m-1000"
    assert live_state["polymarket"]["up"]["mid"] == 0.83
    assert live_state["thresholds"]["favored_mid_threshold"] == 0.80
    assert live_state["signals"][0]["signal_id"] == "sig1"
    assert live_state["active_markouts"]
    assert live_state["data_quality"]["warnings_count"] == 1
    assert live_state["data_quality"]["k_capture"]["status"] == "valid_k"
    assert live_state["live_market_status"]["data_quality_status"] in {"OK", "WARNING", "BAD"}
    assert live_state["current_signal"]["status"] == "NO_SIGNAL"
    assert "live_simulation" in live_state["dashboard_modes"]


def test_dashboard_html_is_generated_when_output_dir_write_live_state_enabled(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True)
    dashboard_path = watch.ensure_dashboard_html(cfg)
    assert dashboard_path == tmp_path / "dashboard.html"
    assert dashboard_path.exists()
    assert "live_state.json" in dashboard_path.read_text(encoding="utf-8")


def test_dashboard_local_live_html_generated_with_embedded_state(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True, local_html_refresh_seconds=7)
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()])
    assert watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), state) is True
    dashboard_path = tmp_path / "dashboard_local_live.html"
    html = dashboard_path.read_text(encoding="utf-8")
    assert dashboard_path.exists()
    assert '<script type="application/json" id="live-state">' in html
    embedded = html.split('<script type="application/json" id="live-state">', 1)[1].split("</script>", 1)[0]
    data = json.loads(embedded)
    assert data["window"]["market_slug"] == "btc-updown-5m-1000"
    assert data["research_only"] is True



def test_dashboard_local_live_html_includes_btc_price_chart(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True)
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot(1_012_000), snapshot(1_013_000)])
    watch.maybe_write_live_state(cfg, window(), snapshot(1_014_000), KDiag(), RTDSCollector(), state)
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    assert "BTC vs Price to Beat" in html
    assert "Chainlink BTC vs captured 5m open K" in html
    assert 'id="btc-price-chart"' in html
    assert "<svg" in html
    assert "Chart.js" not in html
    assert "fetch(" not in html
    assert "<script src=" not in html
    embedded = html.split('<script type="application/json" id="live-state">', 1)[1].split("</script>", 1)[0]
    data = json.loads(embedded)
    assert data["chart"]["title"] == "BTC vs Price to Beat"
    assert data["chart"]["price_to_beat"] == 100_000
    assert len(data["chart"]["points"]) >= 2
    assert data["chart"]["points"][-1]["chainlink_btc"] == 100_100
    assert "Paper strategy entry" in html
    assert "dot binance" not in html
    assert "point.binance_btc" not in html
    assert "#94a3b8" not in html


def test_dashboard_price_chart_marks_paper_strategy_entry_without_duplicate_exit_policy_dots(tmp_path: Path) -> None:
    from pm_sports.research.crypto_5m.paper import create_paper_exit_trackers_for_signal

    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True)
    sig = signal()
    snap_entry = snapshot(sig.signal_ts_ms)
    trackers = create_paper_exit_trackers_for_signal(
        sig,
        exit_policies=("tp_plus_03c", "tp_plus_05c"),
        signal_snapshot=snap_entry,
        k_status="valid_k",
        valid_k=True,
        signal_type="threshold_80",
        source_type="paper_only_threshold",
        threshold_bucket="80",
        window_end_ts=window().end_ts,
    )
    state = watch.LiveWatchState(
        windows=[window()],
        snapshots=[snapshot(1_011_000), snap_entry, snapshot(1_013_000)],
        active_paper_exit_trackers=trackers,
    )
    watch.update_active_paper_markouts(state, snapshot(1_014_000))
    watch.maybe_write_live_state(cfg, window(), snapshot(1_014_000), KDiag(), RTDSCollector(), state)
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    embedded = html.split('<script type="application/json" id="live-state">', 1)[1].split("</script>", 1)[0]
    data = json.loads(embedded)
    markers = data["chart"]["strategy_markers"]
    assert len(markers) == 1
    assert markers[0]["label"] == "threshold_80"
    assert markers[0]["paper_only"] is True
    assert markers[0]["exit_policy_count"] == 2
    assert markers[0]["entry_ask"] == 0.22
    assert markers[0]["btc"] == 100_100
    assert "strategy_markers" in html
    assert "data-paper-entry" in html
    assert "Paper strategy entry" in html


def test_dashboard_price_chart_handles_missing_k_cleanly(tmp_path: Path) -> None:
    class MissingKDiag:
        k_status = "missing_open_tick"
        valid_k = False
        price_to_beat = None
        k_source_ts_ms = None

    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_local_html=True)
    snap = snapshot()
    snap.price_to_beat = None
    snap.price_to_beat_status = "missing_open_tick"
    snap.btc_distance_bps = None
    state = watch.LiveWatchState(windows=[window()], snapshots=[snap])
    watch.maybe_write_live_state(cfg, window(), snap, MissingKDiag(), RTDSCollector(), state)
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    assert "K not captured for this window" in html
    embedded = html.split('<script type="application/json" id="live-state">', 1)[1].split("</script>", 1)[0]
    data = json.loads(embedded)
    assert data["chart"]["price_to_beat_valid"] is False
    assert data["chart"]["missing_k_message"] == "K not captured for this window"

def test_dashboard_local_live_html_is_self_contained_and_uses_configured_reload(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True, local_html_refresh_seconds=7)
    watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState(windows=[window()]))
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    assert "fetch(" not in html
    assert "live_state.json" not in html
    assert "<script src=" not in html
    assert "<link" not in html
    assert "http://" not in html
    assert "https://" not in html
    assert "www." not in html.lower()
    assert "cdn" not in html.lower()
    assert "setTimeout" in html
    assert "7000" in html


def test_dashboard_local_live_html_includes_required_sections(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_local_html=True)
    state = watch.LiveWatchState(windows=[window(warnings=["window duration is 86400s"])], snapshots=[snapshot()], warning_counts=Counter({"demo warning": 1}))
    watch.maybe_write_live_state(cfg, window(warnings=["window duration is 86400s"]), snapshot(), KDiag(), RTDSCollector(), state)
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    for text in [
        "RESEARCH ONLY",
        "Last updated",
        "Auto-refresh",
        "Live Market Status",
        "Current Window",
        "Current Signal",
        "Active Paper Position",
        "Persistent Local State",
        "Live Simulation Mode vs Research Mode",
        "Strategy × Exit Policy",
        "Advanced Research Diagnostics",
        "Data Quality",
    ]:
        assert text in html


def test_dashboard_local_live_html_uses_compact_paper_dashboard_labels(tmp_path: Path) -> None:
    from pm_sports.research.crypto_5m.paper import PaperExitTradeTracker

    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_local_html=True)
    sig = signal()
    sig.underdog_top_ask_size = 1_000
    tracker = PaperExitTradeTracker(sig, exit_policy="tp_plus_10c", signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, signal_type="official_80", window_end_ts=1300)
    tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.27, 0.29)))
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()], signals=[sig], active_paper_exit_trackers=[tracker])
    watch.update_active_paper_markouts(state, snapshot())
    watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), state)
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    for text in [
        "Final Sim PnL",
        "filled positions only",
        "Mark-to-Bid PnL",
        "Open Paper Position",
        "Active Paper Position",
        "Data Quality",
    ]:
        assert text in html
    assert "Forward Paper Markout" not in html


def test_local_persistence_writes_state_files_and_live_state_card(tmp_path: Path) -> None:
    from pm_sports.research.crypto_5m.paper import PaperExitTradeTracker

    cfg = watch.LiveWatchConfig(output_dir=tmp_path / "run", local_state_dir=tmp_path / "state", persist_local_state=True)
    sig = signal()
    sig.underdog_top_ask_size = 1_000
    tracker = PaperExitTradeTracker(sig, exit_policy="tp_plus_10c", signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, signal_type="threshold_80", window_end_ts=1300)
    tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.27, 0.29)))
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()], active_paper_exit_trackers=[tracker])
    watch.update_active_paper_markouts(state, snapshot())

    assert watch.maybe_write_local_persistent_state(cfg, state, current_window=window(), now_ms=snapshot().ts_ms) is True
    assert (tmp_path / "state" / "paper_signals.jsonl").exists()
    assert (tmp_path / "state" / "paper_positions.jsonl").exists()
    assert (tmp_path / "state" / "dashboard_state.json").exists()

    data = watch.build_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), state)
    assert data["persistence"]["enabled"] is True
    assert data["persistence"]["saved_signals"] == 1
    assert data["persistence"]["saved_positions"] == 1
    html = watch.build_local_dashboard_html(data)
    assert "Persistent Local State" in html
    assert "Saved positions" in html


def test_local_persistence_loads_open_positions_detects_gap_and_prevents_duplicate_threshold(tmp_path: Path) -> None:
    from pm_sports.research.crypto_5m.paper import PaperExitTradeTracker

    state_dir = tmp_path / "state"
    cfg = watch.LiveWatchConfig(
        output_dir=tmp_path / "run",
        local_state_dir=state_dir,
        persist_local_state=True,
        monitoring_gap_threshold_seconds=1,
        paper_strategies=("threshold_80",),
        paper_exit_policies=("tp_plus_10c",),
        active_paper_strategy="threshold_80",
        active_paper_exit_policy="tp_plus_10c",
    )
    sig = signal()
    sig.underdog_top_ask_size = 1_000
    tracker = PaperExitTradeTracker(sig, exit_policy="tp_plus_10c", signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, signal_type="threshold_80", window_end_ts=1300)
    tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.27, 0.29)))
    initial = watch.LiveWatchState(windows=[window()])
    initial.paper_exit_rows = [tracker.row]
    old_now = snapshot().ts_ms
    watch.maybe_write_local_persistent_state(cfg, initial, current_window=window(), now_ms=old_now)

    restored = watch.LiveWatchState(windows=[window()])
    status = watch.load_local_persistent_state(cfg, restored, current_window=window(), now_ms=old_now + 5_000)
    assert status["saved_positions"] == 1
    assert status["open_resumed_positions"] == 1
    assert status["monitoring_gap"] is True
    assert restored.active_paper_exit_trackers
    assert f"{window().market_slug}:threshold_80" in restored.emitted_paper_strategy_signals

    created = watch.maybe_add_threshold_paper_signals(cfg, window(), snapshot(), restored)
    assert created == []


def test_no_save_mode_does_not_write_live_state_or_dashboard(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, no_save=True, write_live_state=True)
    assert cfg.should_save is False
    assert cfg.should_write_live_state is False
    assert cfg.should_write_local_html is False
    assert cfg.should_write_final_report is False
    assert watch.ensure_dashboard_html(cfg) is None
    assert watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState()) is False
    assert not (tmp_path / "live_state.json").exists()
    assert not (tmp_path / "dashboard.html").exists()
    assert not (tmp_path / "dashboard_local_live.html").exists()


def test_no_write_local_html_disables_local_dashboard(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=False)
    assert cfg.should_write_live_state is True
    assert cfg.should_write_local_html is False
    assert watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState(windows=[window()])) is True
    assert (tmp_path / "live_state.json").exists()
    assert (tmp_path / "dashboard.html").exists()
    assert not (tmp_path / "dashboard_local_live.html").exists()


def test_existing_dashboard_html_and_live_state_behavior_preserved(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True)
    watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState(windows=[window()]))
    assert (tmp_path / "live_state.json").exists()
    dashboard_html = (tmp_path / "dashboard.html").read_text(encoding="utf-8")
    assert "live_state.json" in dashboard_html
    assert "fetch(" in dashboard_html


def test_startup_instructions_mention_modern_live_pnl_dashboard_url(tmp_path: Path, capsys) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True)
    dashboard_path = watch.ensure_dashboard_html(cfg)
    watch.print_startup_header(
        cfg,
        window(),
        snapshot(),
        KDiag(),
        dashboard_path=dashboard_path,
        dashboard_url="http://127.0.0.1:8765/dashboard_local_live.html",
        state=watch.LiveWatchState(windows=[window()]),
    )
    out = capsys.readouterr().out
    assert "PAPER/RESEARCH ONLY" in out
    assert "Modern live PnL dashboard local file fallback:" in out
    assert f"open {tmp_path / 'dashboard_local_live.html'}" in out
    assert "Dashboard URL: http://127.0.0.1:8765/dashboard_local_live.html" in out
    assert "Dashboard auto-open: enabled (default; use --no-open-dashboard to disable)." in out
    assert "python3 -m http.server" not in out


def test_cli_help_mentions_dashboard_auto_open_default(capsys) -> None:
    try:
        watch.parse_args(["--help"])
    except SystemExit as exc:
        assert exc.code == 0
    else:
        raise AssertionError("expected --help to exit")
    out = capsys.readouterr().out
    normalized = " ".join(out.split())
    assert "--open-dashboard" in out
    assert "--no-open-dashboard" in out
    assert "Default: enabled when the dashboard is served" in normalized


def test_dashboard_server_helper_binds_localhost_and_returns_url_paths(tmp_path: Path) -> None:
    (tmp_path / "dashboard.html").write_text("<html>ok</html>", encoding="utf-8")
    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")
    server = watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    try:
        assert server.host == "127.0.0.1"
        assert server.port > 0
        assert server.url == f"http://127.0.0.1:{server.port}/dashboard_local_live.html"
        assert server.dashboard_path == tmp_path / "dashboard.html"
        assert server.local_dashboard_path == tmp_path / "dashboard_local_live.html"
        assert server.thread.daemon
    finally:
        server.shutdown()


def test_dashboard_server_serves_modern_local_live_dashboard_as_primary(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_live_state=True, write_local_html=True)
    watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState(windows=[window()], snapshots=[snapshot()]))
    server = watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    try:
        assert server.url.endswith("/dashboard_local_live.html")
        with urllib.request.urlopen(server.url, timeout=2) as response:
            html = response.read().decode("utf-8")
        for text_value in ["Final Sim PnL", "BTC vs Price to Beat", "Strategy × Exit Policy"]:
            assert text_value in html
    finally:
        server.shutdown()


def test_dashboard_server_stop_frees_port_and_stops_responding(tmp_path: Path) -> None:
    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")
    server = watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    url = server.url
    port = server.port
    with urllib.request.urlopen(url, timeout=2) as response:
        assert response.status == 200

    watch.stop_dashboard_server(server)

    replacement = watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=port, max_port_attempts=1)
    try:
        assert replacement.port == port
    finally:
        watch.stop_dashboard_server(replacement)
    try:
        urllib.request.urlopen(url, timeout=0.2)
    except Exception:
        pass
    else:
        raise AssertionError("dashboard server should not respond after stop_dashboard_server")


def test_dashboard_server_validation_succeeds_for_modern_dashboard_content(tmp_path: Path) -> None:
    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")
    server = watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    try:
        watch.validate_dashboard_server(server)
    finally:
        watch.stop_dashboard_server(server)


def test_dashboard_server_validation_fails_clearly_for_missing_or_wrong_dashboard(tmp_path: Path) -> None:
    try:
        watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    except watch.DashboardValidationError as exc:
        assert "Dashboard check failed" in str(exc)
        assert "missing" in str(exc)
    else:
        raise AssertionError("expected missing dashboard_local_live.html to fail validation")

    (tmp_path / "dashboard_local_live.html").write_text("<html>legacy or incomplete</html>", encoding="utf-8")
    try:
        watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=0)
    except watch.DashboardValidationError as exc:
        assert "Dashboard check failed" in str(exc)
        assert "missing markers" in str(exc)
        assert "Final Sim PnL" in str(exc)
    else:
        raise AssertionError("expected dashboard with wrong content to fail validation")


def test_open_dashboard_only_runs_after_validation_success(tmp_path: Path, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(watch.webbrowser, "open", lambda url: opened.append(url))

    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_local_html=True, dashboard_port=0)
    server, error = watch.start_dashboard_server_for_config(cfg)
    assert server is None
    assert error is not None
    assert "Dashboard check failed" in error
    assert opened == []

    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")
    server, error = watch.start_dashboard_server_for_config(cfg)
    try:
        assert error is None
        assert server is not None
        assert opened == [server.url]
        assert server.url.endswith("/dashboard_local_live.html")
    finally:
        watch.stop_dashboard_server(server)


def test_default_config_opens_dashboard_when_serving_enabled(tmp_path: Path, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(watch.webbrowser, "open", lambda url: opened.append(url))
    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")

    cfg = watch.LiveWatchConfig(output_dir=tmp_path, dashboard_port=0)
    assert cfg.should_serve_dashboard
    assert cfg.should_open_dashboard

    server, error = watch.start_dashboard_server_for_config(cfg)
    try:
        assert error is None
        assert server is not None
        assert opened == [server.url]
        assert server.url.endswith("/dashboard_local_live.html")
    finally:
        watch.stop_dashboard_server(server)


def test_no_open_dashboard_flag_prevents_opening(tmp_path: Path, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(watch.webbrowser, "open", lambda url: opened.append(url))
    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")

    cfg = watch.config_from_args(
        watch.parse_args(["--output-dir", str(tmp_path), "--dashboard-port", "0", "--no-open-dashboard"])
    )
    assert cfg.should_serve_dashboard
    assert cfg.open_dashboard is False
    assert not cfg.should_open_dashboard

    server, error = watch.start_dashboard_server_for_config(cfg)
    try:
        assert error is None
        assert server is not None
        assert opened == []
    finally:
        watch.stop_dashboard_server(server)


def test_no_save_prevents_auto_open_and_server_default(monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(watch.webbrowser, "open", lambda url: opened.append(url))

    cfg = watch.config_from_args(watch.parse_args(["--no-save"]))
    assert cfg.output_dir is None
    assert not cfg.should_save
    assert not cfg.should_serve_dashboard
    assert not cfg.should_open_dashboard

    server, error = watch.start_dashboard_server_for_config(cfg)
    assert server is None
    assert error is None
    assert opened == []


def test_dashboard_server_port_conflict_falls_back_to_next_available_port(tmp_path: Path) -> None:
    (tmp_path / "dashboard_local_live.html").write_text(modern_dashboard_html(), encoding="utf-8")
    busy_socket = socket.socket()
    busy_socket.bind(("127.0.0.1", 0))
    busy_socket.listen(1)
    busy_port = int(busy_socket.getsockname()[1])
    try:
        server = watch.start_dashboard_server(tmp_path, host="127.0.0.1", port=busy_port, max_port_attempts=20)
        try:
            assert server.port != busy_port
            assert busy_port < server.port <= min(65535, busy_port + 19)
            assert server.url == f"http://127.0.0.1:{server.port}/dashboard_local_live.html"
        finally:
            watch.stop_dashboard_server(server)
    finally:
        busy_socket.close()


def test_warning_counters_aggregate_correctly() -> None:
    counter: Counter[str] = Counter()
    watch.add_warning_counts(counter, ["a", "b", "a"])
    snap = snapshot()
    snap.chainlink_ts_source = snap.ts_ms - 20_000
    watch.add_feed_warnings(counter, snap, now_ms=snap.ts_ms)
    assert counter["a"] == 2
    assert counter["b"] == 1
    assert counter["chainlink_feed_stale"] == 1


def test_refresh_seconds_controls_render_cadence_independent_from_poll(monkeypatch) -> None:
    cfg = watch.LiveWatchConfig(refresh_seconds=2.0, poll_orderbook_seconds=0.25, print_every_snapshot=True)
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()])
    rendered: list[int] = []

    def fake_render(*_args, **_kwargs) -> None:
        rendered.append(1)

    monkeypatch.setattr(watch, "render_live", fake_render)
    k_manager = type("K", (), {"diagnostic_for_window": lambda self, _window, now_ms=None: KDiag()})()
    rtds = RTDSCollector()
    assert watch.maybe_render_live(cfg, window(), snapshot(1_012_000), k_manager, rtds, state, now_monotonic=10.0) is True
    assert watch.maybe_render_live(cfg, window(), snapshot(1_012_250), k_manager, rtds, state, now_monotonic=10.25) is False
    assert watch.maybe_render_live(cfg, window(), snapshot(1_014_000), k_manager, rtds, state, now_monotonic=12.0) is True
    assert len(rendered) == 2


def test_finalize_summary_does_not_double_count_snapshot_warnings() -> None:
    cfg = watch.LiveWatchConfig()
    snap = snapshot()
    snap.warnings.append("wide_mid_sum")
    state = watch.LiveWatchState(windows=[window()], snapshots=[snap])
    watch.add_warning_counts(state.warning_counts, snap.warnings)
    watch.add_warning_counts(state.warning_counts, ["chainlink_feed_stale"])
    k_manager = type("K", (), {"diagnostics_for_windows": lambda self, windows, now_ms=None: []})()
    summary = watch.finalize_run(cfg, state, k_manager, RTDSCollector(), store=None)
    assert summary["warning_counts"]["wide_mid_sum"] == 1
    assert summary["warning_counts"]["chainlink_feed_stale"] == 1
    assert sum(summary["warning_counts"].values()) == 2


def test_report_local_html_generated_at_finalization(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_final_report=True)
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()])
    k_manager = type("K", (), {"diagnostics_for_windows": lambda self, windows, now_ms=None: []})()
    rtds = RTDSCollector()
    rtds.stats.chainlink_ticks_received = 3
    rtds.stats.chainlink_ticks_parsed = 2
    rtds.stats.chainlink_parse_errors = 1
    summary = watch.finalize_run(cfg, state, k_manager, rtds, store=None)
    report_path = tmp_path / "report_local.html"
    html = report_path.read_text(encoding="utf-8")
    assert report_path.exists()
    assert "BTC 5m Overreaction Final Report" in html
    assert "Chainlink ticks received" in html
    assert "Threshold Crossings" in html
    assert "Official Signals" in html
    assert summary["chainlink_ticks_received"] == 3


def test_report_local_html_handles_zero_signals_and_empty_tables() -> None:
    state = watch.LiveWatchState()
    html = watch.build_final_report_html(
        summary={"warning_counts": {}, "threshold_sweep": {}, "n_signals": 0},
        state=state,
        k_diagnostics=[],
        early_window_extremes=[],
        near_misses=[],
        rtds=RTDSCollector(),
        run_ended_ms=state.started_at_ms,
    )
    assert "No official signals observed." in html
    assert "No early_window_extremes rows generated." in html
    assert "No near_misses rows generated." in html
    assert "No warnings counted." in html


def test_report_local_html_handles_one_signal(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_final_report=True)
    sig = signal()
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()], signals=[sig])
    state.active_trackers.append(SignalMarkoutTracker(sig, window_end_ts=1300))
    watch.update_active_markouts(state, snapshot())
    k_manager = type("K", (), {"diagnostics_for_windows": lambda self, windows, now_ms=None: []})()
    watch.finalize_run(cfg, state, k_manager, RTDSCollector(), store=None)
    html = (tmp_path / "report_local.html").read_text(encoding="utf-8")
    assert "sig1" in html
    assert "Official Signals" in html
    assert "reached 0.30" in html
    assert "recovered +5c" in html


def test_end_summary_handles_zero_signals() -> None:
    text = watch.format_end_summary({"n_signals": 0, "n_snapshots": 3, "warning_counts": {}, "main_zero_signal_reason": "favored_mid_below_threshold"})
    assert "signals: 0" in text
    assert "zero-signal reason: favored_mid_below_threshold" in text


def test_end_summary_handles_one_signal() -> None:
    text = watch.format_end_summary({"n_signals": 1, "n_snapshots": 4, "warning_counts": {"w": 1}, "signals_by_underdog": {"Down": 1}, "recovered_05_count": 1, "recovered_10_count": 0})
    assert "signals: 1" in text
    assert "signals by underdog: {'Down': 1}" in text
    assert "recovered +5c/+10c: 1 / 0" in text


def test_stale_feed_warning_logic_works() -> None:
    snap = snapshot()
    assert watch.stale_feed_warnings(snap, now_ms=snap.ts_ms) == []
    snap.chainlink_ts_source = snap.ts_ms - 10_001
    snap.binance_ts_source = snap.ts_ms - 20_000
    warnings = watch.stale_feed_warnings(snap, now_ms=snap.ts_ms)
    assert "chainlink_feed_stale" in warnings
    assert "binance_feed_stale" in warnings
    snap.chainlink_ts_source = None
    assert "chainlink_feed_missing" in watch.stale_feed_warnings(snap, now_ms=snap.ts_ms)


def test_live_watcher_no_save_does_not_write_paper_artifacts(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, no_save=True, write_live_state=True, write_final_report=True)
    assert cfg.should_save is False
    assert watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState()) is False
    assert not (tmp_path / "forward_paper_signals.csv").exists()
    assert not (tmp_path / "paper_summary.json").exists()
    assert not (tmp_path / "paper_trades.csv").exists()
    assert not (tmp_path / "paper_exit_summary.json").exists()
    assert not (tmp_path / "paper_strategy_exit_summary.csv").exists()


def test_output_dir_writes_paper_artifacts(tmp_path: Path) -> None:
    from pm_sports.research.crypto_5m.paper import ForwardPaperTracker, PaperExitTradeTracker
    from pm_sports.research.crypto_5m.store import Crypto5MStore

    cfg = watch.LiveWatchConfig(output_dir=tmp_path)
    sig = signal()
    sig.underdog_top_ask_size = 1_000
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()], signals=[sig])
    tracker = ForwardPaperTracker(sig, signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, threshold_bucket="80", window_end_ts=1300)
    tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.28, 0.30)))
    exit_tracker = PaperExitTradeTracker(sig, exit_policy="tp_plus_05c", signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, threshold_bucket="80", window_end_ts=1300)
    exit_tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.28, 0.30)))
    state.active_paper_trackers.append(tracker)
    state.active_paper_exit_trackers.append(exit_tracker)
    watch.update_active_paper_markouts(state, snapshot())
    k_manager = type("K", (), {"diagnostics_for_windows": lambda self, windows, now_ms=None: []})()
    summary = watch.finalize_run(cfg, state, k_manager, RTDSCollector(), store=Crypto5MStore(tmp_path))
    assert (tmp_path / "forward_paper_signals.csv").exists()
    assert (tmp_path / "paper_summary.json").exists()
    assert (tmp_path / "paper_trades.csv").exists()
    assert (tmp_path / "paper_exit_summary.json").exists()
    assert (tmp_path / "paper_strategy_exit_summary.csv").exists()
    assert (tmp_path / "observer_summary.json").exists()
    paper_summary = json.loads((tmp_path / "paper_summary.json").read_text(encoding="utf-8"))
    assert paper_summary["overall"]["signals_count"] == 1
    assert summary["forward_paper_markout"]["overall"]["signals_count"] == 1
    paper_exit_summary = json.loads((tmp_path / "paper_exit_summary.json").read_text(encoding="utf-8"))
    assert paper_exit_summary["overall"]["trades_count"] == 1
    assert summary["paper_exit_summary"]["overall"]["trades_count"] == 1
    csv_text = (tmp_path / "forward_paper_signals.csv").read_text(encoding="utf-8")
    assert "entry_ask" in csv_text
    assert "hit_plus_05c" in csv_text
    assert "live_paper_pnl" in csv_text
    paper_trades_text = (tmp_path / "paper_trades.csv").read_text(encoding="utf-8")
    assert "exit_policy" in paper_trades_text
    assert "realized_sim_pnl" in paper_trades_text
    assert "dynamic_target_bid" in paper_trades_text
    assert "normalization_hit" in paper_trades_text
    assert "exit_status" in paper_trades_text
    assert "live_mark_to_market_pnl" in paper_trades_text
    assert "tp_plus_05c" in paper_trades_text
    assert (tmp_path / "paper_strategy_summary.json").exists()


def test_live_state_contains_paper_strategies() -> None:
    from pm_sports.research.crypto_5m.paper import ForwardPaperTracker

    sig = signal()
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()], signals=[sig])
    tracker = ForwardPaperTracker(sig, signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, signal_type="official_80")
    tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.27, 0.29)))
    state.active_paper_trackers.append(tracker)
    watch.update_active_paper_markouts(state, snapshot())
    data = watch.build_live_state(watch.LiveWatchConfig(active_paper_strategy="official_80", active_paper_exit_policy="tp_plus_05c"), window(), snapshot(), KDiag(), RTDSCollector(), state)
    assert "paper_strategies" in data
    assert data["paper_strategies"][0]["strategy_id"] == "official_80"
    assert data["paper_strategies"][0]["live_edge_cents"] is not None


def test_live_state_contains_explicit_exit_policy_summaries() -> None:
    from pm_sports.research.crypto_5m.paper import PaperExitTradeTracker

    sig = signal()
    sig.underdog_top_ask_size = 1_000
    exit_tracker = PaperExitTradeTracker(sig, exit_policy="tp_plus_05c", signal_snapshot=snapshot(), k_status="valid_k", valid_k=True, signal_type="official_80")
    exit_tracker.update(MarketSnapshot("event", sig.market_slug, "0xcond", sig.signal_ts_ms + 5_000, ob("UPTOKEN", 0.70, 0.72), ob("DOWNTOKEN", 0.28, 0.30)))
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()], signals=[sig], paper_exit_rows=[exit_tracker.row])
    data = watch.build_live_state(
        watch.LiveWatchConfig(active_paper_strategy="official_80", active_paper_exit_policy="tp_plus_05c"),
        window(),
        snapshot(),
        KDiag(),
        RTDSCollector(),
        state,
    )
    assert "paper_exit_summary" in data
    assert "paper_strategy_exit_summary" in data
    assert data["paper_exit_summary"]["overall"]["trades_count"] == 1
    row = next(row for row in data["paper_strategy_exit_summary"] if row["strategy_id"] == "official_80" and row["exit_policy"] == "tp_plus_05c")
    assert row["closed_trades"] == 1
    assert row["normalized_trades"] == 1
    assert row["no_exit_trades"] == 0
    assert row["hit_rate"] == 1.0
    assert row["filled_positions"] == 1
    assert row["total_final_sim_pnl"] is not None
    assert data["current_signal"]["status"] == "NORMALIZED"
    assert data["current_signal"]["strategy"] == "official_80"
    assert data["current_signal"]["exit_policy"] == "tp_plus_05c"
    assert data["strategy_summary"]
    assert "Total Sim PnL" in data["strategy_summary"][0]


def test_compact_block_includes_paper_strategies_section() -> None:
    block = compact_block()
    assert "Paper strategies" in block
    assert "Strategy × Exit Policy" in block
    assert "Final Sim PnL" in block
    assert "Open Mark-to-Market" not in block
    assert "Live/Unrealized" not in block
    assert "HitRate" in block


def test_dashboard_and_report_include_paper_strategy_section(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, write_local_html=True, write_live_state=True, write_final_report=True)
    state = watch.LiveWatchState(windows=[window()], snapshots=[snapshot()])
    watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), state)
    html = (tmp_path / "dashboard_local_live.html").read_text(encoding="utf-8")
    assert "Strategy × Exit Policy" in html
    assert "Final Sim PnL" in html
    assert "Open Mark-to-Market" not in html
    assert "Live/Unrealized MTM" not in html
    assert "Current Target" in html
    assert "Normalized" in html
    assert "No Exit" in html
    assert "Hit Rate" in html
    assert "fixed $100.00" in html
    assert "latest/current BID mark" in html
    dashboard_html = (tmp_path / "dashboard.html").read_text(encoding="utf-8")
    assert "paper-strategies" in dashboard_html
    assert "Final Sim PnL" in dashboard_html
    k_manager = type("K", (), {"diagnostics_for_windows": lambda self, windows, now_ms=None: []})()
    watch.finalize_run(cfg, state, k_manager, RTDSCollector(), store=None)
    report_html = (tmp_path / "report_local.html").read_text(encoding="utf-8")
    assert "Strategy × Exit Policy" in report_html
    assert "Final Sim PnL" in report_html
    assert "Live/Unrealized MTM" not in report_html
    assert "Hit Rate" in report_html


def test_no_save_mode_does_not_write_strategy_summary_artifact(tmp_path: Path) -> None:
    cfg = watch.LiveWatchConfig(output_dir=tmp_path, no_save=True, write_live_state=True, write_final_report=True)
    assert watch.maybe_write_live_state(cfg, window(), snapshot(), KDiag(), RTDSCollector(), watch.LiveWatchState()) is False
    assert not (tmp_path / "paper_strategy_summary.json").exists()
    assert not (tmp_path / "paper_strategy_exit_summary.csv").exists()


def test_threshold_passive_strategy_emits_once_per_window_per_threshold() -> None:
    cfg = watch.LiveWatchConfig(paper_strategies=("threshold_70", "threshold_75"))
    win = window()
    state = watch.LiveWatchState(windows=[win])
    snap1 = snapshot(1_012_000)
    created1 = watch.maybe_add_threshold_paper_signals(cfg, win, snap1, state)
    created2 = watch.maybe_add_threshold_paper_signals(cfg, win, snapshot(1_013_000), state)
    assert [row.signal_type for row in created1] == ["threshold_70", "threshold_75"]
    assert created2 == []
    assert len(state.active_paper_trackers) == 2
    assert len(state.emitted_paper_strategy_signals) == 2


def test_cli_defaults_include_all_paper_strategies_and_capital() -> None:
    cfg = watch.config_from_args(watch.parse_args([]))
    assert cfg.output_dir is not None
    assert cfg.output_dir.as_posix().startswith("data/reports/crypto_5m/overreaction/live_auto_")
    assert cfg.should_save
    assert cfg.should_write_live_state
    assert cfg.should_write_local_html
    assert cfg.should_serve_dashboard
    assert cfg.open_dashboard is True
    assert cfg.should_open_dashboard
    assert cfg.dashboard_host == "127.0.0.1"
    assert cfg.dashboard_port == 8765
    assert cfg.paper_strategies == ("official_80", "threshold_70", "threshold_75", "threshold_80", "threshold_85", "threshold_90")
    assert cfg.paper_exit_policies == (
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
    assert not any(policy.startswith("time_") or policy == "preclose_30s" for policy in cfg.paper_exit_policies)
    assert cfg.paper_capital_per_signal == 100.0
    assert cfg.paper_fill_mode == "top_of_book_required"


def test_cli_no_serve_dashboard_disables_embedded_server() -> None:
    cfg = watch.config_from_args(watch.parse_args(["--no-serve-dashboard"]))
    assert cfg.output_dir is not None
    assert cfg.should_save
    assert cfg.serve_dashboard is False
    assert cfg.open_dashboard is False
    assert not cfg.should_serve_dashboard
    assert not cfg.should_open_dashboard


def test_cli_no_save_default_does_not_auto_output_or_serve() -> None:
    cfg = watch.config_from_args(watch.parse_args(["--no-save"]))
    assert cfg.output_dir is None
    assert not cfg.should_save
    assert not cfg.should_write_live_state
    assert not cfg.should_write_local_html
    assert not cfg.should_write_final_report
    assert not cfg.should_serve_dashboard
    assert cfg.open_dashboard is False
    assert not cfg.should_open_dashboard


def test_cli_rejects_serve_dashboard_with_no_save() -> None:
    try:
        watch.config_from_args(watch.parse_args(["--no-save", "--serve-dashboard"]))
    except ValueError as exc:
        assert "--serve-dashboard cannot be used with --no-save" in str(exc)
    else:
        raise AssertionError("expected --serve-dashboard with --no-save to fail clearly")
