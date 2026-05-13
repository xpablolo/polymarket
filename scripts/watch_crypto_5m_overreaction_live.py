#!/usr/bin/env python3
"""Live terminal monitor for BTC 5m Up/Down early-overreaction research.

Research-only: public/no-auth Gamma, CLOB orderbooks, and RTDS price reads.
No wallet/auth/private keys/orders/real trading/ML/fair value; simulated paper PnL diagnostics only.
"""
from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import MISSING, asdict, dataclass, field, fields as dataclass_fields, is_dataclass
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable
import webbrowser

# Allow direct execution from the repository root with PYTHONPATH=src, while
# keeping imports explicit for pytest's configured pythonpath.
from pm_sports.research.crypto_5m.diagnostics import build_early_window_extremes, build_near_misses
from pm_sports.research.crypto_5m.discovery import GammaClient, discover_btc_5m_window
from pm_sports.research.crypto_5m.k_capture import KCaptureManager
from pm_sports.research.crypto_5m.orderbook import ClobOrderBookClient, fetch_market_snapshot
from pm_sports.research.crypto_5m.overreaction import OverreactionConfig, SignalMarkoutTracker, detect_early_overreaction
from pm_sports.research.crypto_5m.paper import (
    DEFAULT_PAPER_CAPITAL_PER_SIGNAL,
    DEFAULT_PAPER_EXIT_POLICIES,
    DEFAULT_PAPER_FILL_MODE,
    DEFAULT_PAPER_STRATEGIES,
    NO_NORMALIZATION_STATUS,
    ForwardPaperSignalRow,
    ForwardPaperTracker,
    PaperExitTradeRow,
    PaperExitTradeTracker,
    create_paper_exit_trackers_for_signal,
    exit_policy_spec,
    summarize_paper_exit_rows,
    summarize_paper_exit_strategies,
    summarize_paper_rows,
    summarize_paper_strategies,
)
from pm_sports.research.crypto_5m.reports import build_observer_summary, print_console_summary
from pm_sports.research.crypto_5m.rtds import RTDSCollector
from pm_sports.research.crypto_5m.schemas import BTC5MMarketWindow, MarketSnapshot, OverreactionSignal, SignalMarkout
from pm_sports.research.crypto_5m.store import Crypto5MStore

LOGGER = logging.getLogger(__name__)
STALE_FEED_AFTER_MS = 10_000
DATA_NOTE_GAMMA_DURATION = "Data note: Gamma duration inconsistent; using slug-implied 300s BTC windows."
ORDERBOOK_LOGGER_NAME = "pm_sports.research.crypto_5m.orderbook"
DISCOVERY_LOGGER_NAME = "pm_sports.research.crypto_5m.discovery"
RAW_LOGGER_NAMES = (ORDERBOOK_LOGGER_NAME, DISCOVERY_LOGGER_NAME)
DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = 8765
DEFAULT_DASHBOARD_PORT_ATTEMPTS = 11
DASHBOARD_JSON_FILENAME = "dashboard.html"
DASHBOARD_LOCAL_LIVE_FILENAME = "dashboard_local_live.html"
DASHBOARD_VALIDATION_MARKERS = ("BTC vs Price to Beat", "Strategy × Exit Policy", "Final Sim PnL")
DEFAULT_AUTO_OUTPUT_DIR_BASE = Path("data/reports/crypto_5m/overreaction")
DEFAULT_LOCAL_STATE_DIR = DEFAULT_AUTO_OUTPUT_DIR_BASE / "state"
LOCAL_STATE_SCHEMA_VERSION = 1
MONITORING_GAP_THRESHOLD_SECONDS = 90.0
PERSISTED_SIGNALS_FILENAME = "paper_signals.jsonl"
PERSISTED_POSITIONS_FILENAME = "paper_positions.jsonl"
PERSISTED_DASHBOARD_STATE_FILENAME = "dashboard_state.json"


class DashboardHTTPRequestHandler(SimpleHTTPRequestHandler):
    """Quiet stdlib file server handler for the generated dashboard artifacts."""

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.debug("dashboard_http: " + format, *args)


class DashboardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class DashboardValidationError(RuntimeError):
    """Raised when the local dashboard server starts but does not serve the modern dashboard."""


@dataclass(slots=True)
class DashboardServer:
    server: DashboardHTTPServer
    thread: threading.Thread
    output_dir: Path
    host: str
    port: int
    url: str
    dashboard_path: Path
    local_dashboard_path: Path
    stopped: bool = False

    def shutdown(self, *, timeout: float = 2.0) -> None:
        if self.stopped:
            return
        self.stopped = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=timeout)


@dataclass(slots=True)
class LiveWatchConfig:
    duration_minutes: float = 0.0
    refresh_seconds: float = 1.0
    poll_orderbook_seconds: float = 1.0
    favored_mid_threshold: float = 0.80
    near_thresholds: tuple[float, ...] = (0.70, 0.75, 0.80, 0.85, 0.90)
    underdog_ask_max: float = 0.25
    max_seconds_from_start: float = 60.0
    min_time_remaining: float = 240.0
    output_dir: Path | None = None
    no_save: bool = False
    debug: bool = False
    compact: bool = False
    terminal_mode: str = "compact"
    show_warnings: bool = False
    show_raw_logs: bool = False
    warnings_summary_every_seconds: float = 60.0
    write_live_state: bool | None = None
    write_local_html: bool | None = None
    local_html_refresh_seconds: float = 2.0
    write_final_report: bool | None = None
    serve_dashboard: bool | None = None
    dashboard_host: str = DEFAULT_DASHBOARD_HOST
    dashboard_port: int = DEFAULT_DASHBOARD_PORT
    open_dashboard: bool | None = None
    persist_local_state: bool | None = None
    local_state_dir: Path = DEFAULT_LOCAL_STATE_DIR
    monitoring_gap_threshold_seconds: float = MONITORING_GAP_THRESHOLD_SECONDS
    print_every_snapshot: bool = False
    gamma_base_url: str = "https://gamma-api.polymarket.com"
    clob_base_url: str = "https://clob.polymarket.com"
    rtds_sample_limit: int = 2_000
    paper_strategies: tuple[str, ...] = DEFAULT_PAPER_STRATEGIES
    paper_exit_policies: tuple[str, ...] = DEFAULT_PAPER_EXIT_POLICIES
    active_paper_strategy: str = "official_80"
    active_paper_exit_policy: str = "normalize_dynamic_balanced"
    paper_capital_per_signal: float = DEFAULT_PAPER_CAPITAL_PER_SIGNAL
    paper_fill_mode: str = DEFAULT_PAPER_FILL_MODE

    @property
    def should_save(self) -> bool:
        return self.output_dir is not None and not self.no_save

    @property
    def is_compact(self) -> bool:
        return self.terminal_mode == "compact" or self.compact

    @property
    def should_write_live_state(self) -> bool:
        if self.no_save or self.output_dir is None:
            return False
        if self.write_live_state is None:
            return True
        return bool(self.write_live_state)

    @property
    def should_write_local_html(self) -> bool:
        if self.no_save or self.output_dir is None:
            return False
        if self.write_local_html is None:
            return True
        return bool(self.write_local_html)

    @property
    def should_write_final_report(self) -> bool:
        if self.no_save or self.output_dir is None:
            return False
        if self.write_final_report is None:
            return True
        return bool(self.write_final_report)

    @property
    def should_serve_dashboard(self) -> bool:
        if self.no_save or self.output_dir is None:
            return False
        if self.serve_dashboard is None:
            return self.should_write_live_state or self.should_write_local_html
        return bool(self.serve_dashboard)

    @property
    def should_open_dashboard(self) -> bool:
        if not self.should_serve_dashboard:
            return False
        if self.open_dashboard is None:
            return True
        return bool(self.open_dashboard)

    @property
    def should_persist_local_state(self) -> bool:
        if self.no_save:
            return False
        if self.persist_local_state is None:
            return True
        return bool(self.persist_local_state)

    def overreaction_config(self) -> OverreactionConfig:
        return OverreactionConfig(
            favored_mid_threshold=self.favored_mid_threshold,
            underdog_ask_max=self.underdog_ask_max,
            max_seconds_from_start=self.max_seconds_from_start,
            min_time_remaining=self.min_time_remaining,
        )


@dataclass(slots=True)
class LiveWatchState:
    windows: list[BTC5MMarketWindow] = field(default_factory=list)
    snapshots: list[MarketSnapshot] = field(default_factory=list)
    signals: list[OverreactionSignal] = field(default_factory=list)
    markouts: list[SignalMarkout] = field(default_factory=list)
    active_trackers: list[SignalMarkoutTracker] = field(default_factory=list)
    active_paper_trackers: list[ForwardPaperTracker] = field(default_factory=list)
    paper_rows: list[ForwardPaperSignalRow] = field(default_factory=list)
    active_paper_exit_trackers: list[PaperExitTradeTracker] = field(default_factory=list)
    paper_exit_rows: list[PaperExitTradeRow] = field(default_factory=list)
    emitted_windows: set[str] = field(default_factory=set)
    emitted_window_messages: set[str] = field(default_factory=set)
    emitted_signal_alerts: set[str] = field(default_factory=set)
    emitted_k_captures: set[str] = field(default_factory=set)
    emitted_paper_strategy_signals: set[str] = field(default_factory=set)
    emitted_data_notes: set[str] = field(default_factory=set)
    warning_counts: Counter[str] = field(default_factory=Counter)
    started_monotonic: float = field(default_factory=time.monotonic)
    last_render_monotonic: float | None = None
    last_warning_summary_monotonic: float | None = None
    latest_snapshot: MarketSnapshot | None = None
    started_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    persistence: dict[str, Any] = field(default_factory=dict)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Live BTC 5m Up/Down overreaction terminal monitor (research-only).")
    parser.add_argument("--duration-minutes", type=float, default=0.0, help="Duration in minutes. 0 means run until Ctrl+C.")
    parser.add_argument("--refresh-seconds", type=float, default=1.0, help="Seconds between terminal refreshes.")
    parser.add_argument("--poll-orderbook-seconds", type=float, default=1.0, help="Seconds between public CLOB orderbook polls.")
    parser.add_argument("--favored-mid-threshold", type=float, default=0.80, help="Official detector favored midpoint threshold.")
    parser.add_argument("--near-thresholds", default="0.70,0.75,0.80,0.85,0.90", help="Comma-separated favored-mid thresholds shown in early-window status.")
    parser.add_argument("--underdog-ask-max", type=float, default=0.25, help="Official detector underdog ask maximum.")
    parser.add_argument("--max-seconds-from-start", type=float, default=60.0, help="Official detector max seconds from window start.")
    parser.add_argument("--min-time-remaining", type=float, default=240.0, help="Official detector minimum seconds remaining.")
    parser.add_argument("--output-dir", type=Path, default=None, help="If provided and not --no-save, write observer artifacts here.")
    parser.add_argument("--no-save", action="store_true", help="Do not create or write observer artifacts.")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging.")
    parser.add_argument("--compact", action="store_true", help="Deprecated alias for --terminal-mode compact.")
    parser.add_argument("--terminal-mode", choices=("compact", "full"), default="compact", help="Terminal block density. compact fits one screen; full includes identifiers and diagnostics.")
    parser.add_argument("--show-warnings", action="store_true", help="Print compact warning summaries at the requested cadence.")
    parser.add_argument("--show-raw-logs", action="store_true", help="Do not suppress raw Python logging from discovery/orderbook helpers.")
    parser.add_argument("--warnings-summary-every-seconds", type=float, default=60.0, help="Cadence for --show-warnings terminal summaries.")
    parser.add_argument("--write-live-state", action=argparse.BooleanOptionalAction, default=None, help="Write live_state.json/dashboard.html when --output-dir is set. Default: enabled with --output-dir, disabled without it.")
    parser.add_argument("--write-local-html", action=argparse.BooleanOptionalAction, default=None, help="Write self-contained dashboard_local_live.html when --output-dir is set. Default: enabled with --output-dir, disabled with --no-save.")
    parser.add_argument("--local-html-refresh-seconds", type=float, default=2.0, help="Auto-reload cadence for dashboard_local_live.html.")
    parser.add_argument("--write-final-report", action=argparse.BooleanOptionalAction, default=None, help="Write self-contained report_local.html at finalization when --output-dir is set. Default: enabled with --output-dir, disabled with --no-save.")
    parser.add_argument("--serve-dashboard", action=argparse.BooleanOptionalAction, default=None, help="Host the generated dashboard from the output dir. Default: enabled when saving live state, disabled with --no-save.")
    parser.add_argument("--dashboard-host", default=DEFAULT_DASHBOARD_HOST, help="Local dashboard bind host. Defaults to 127.0.0.1.")
    parser.add_argument("--dashboard-port", type=int, default=DEFAULT_DASHBOARD_PORT, help="Local dashboard port. If busy, the watcher tries the next few ports.")
    parser.add_argument(
        "--open-dashboard",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Open the dashboard URL in the default browser after the modern dashboard validates. "
            "Default: enabled when the dashboard is served; use --no-open-dashboard to disable."
        ),
    )
    parser.add_argument("--persist-local-state", action=argparse.BooleanOptionalAction, default=None, help="Persist paper dashboard state under --local-state-dir. Default: enabled unless --no-save.")
    parser.add_argument("--local-state-dir", type=Path, default=DEFAULT_LOCAL_STATE_DIR, help="Directory for persistent local dashboard paper state.")
    parser.add_argument("--monitoring-gap-threshold-seconds", type=float, default=MONITORING_GAP_THRESHOLD_SECONDS, help="Warn when local state resumes after this many offline seconds.")
    parser.add_argument("--print-every-snapshot", action="store_true", help="Append every live block instead of clearing the terminal.")
    parser.add_argument("--gamma-base-url", default="https://gamma-api.polymarket.com", help="Public Gamma API base URL.")
    parser.add_argument("--clob-base-url", default="https://clob.polymarket.com", help="Public CLOB API base URL.")
    parser.add_argument("--rtds-sample-limit", type=int, default=2_000, help="Max raw RTDS samples to write if saving.")
    parser.add_argument("--paper-strategies", default=",".join(DEFAULT_PAPER_STRATEGIES), help="Comma-separated paper strategy ids to track (research-only).")
    parser.add_argument("--paper-exit-policies", default=",".join(DEFAULT_PAPER_EXIT_POLICIES), help="Comma-separated explicit paper-only exit policies to compare.")
    parser.add_argument("--active-paper-strategy", default="official_80", help="Selected paper strategy displayed in Live Simulation Mode.")
    parser.add_argument("--active-paper-exit-policy", default="normalize_dynamic_balanced", help="Selected exit policy displayed in Live Simulation Mode.")
    parser.add_argument("--paper-capital-per-signal", type=float, default=DEFAULT_PAPER_CAPITAL_PER_SIGNAL, help="Fixed simulated paper dollars allocated per signal/iteration.")
    parser.add_argument("--paper-fill-mode", choices=("top_of_book_required",), default=DEFAULT_PAPER_FILL_MODE, help="Paper fill liquidity assumption. top_of_book_required marks rows unclean when top ask notional is insufficient.")
    return parser.parse_args(argv)


def config_from_args(args: argparse.Namespace) -> LiveWatchConfig:
    terminal_mode = "compact" if bool(args.compact) else str(args.terminal_mode)
    no_save = bool(args.no_save)
    if no_save and args.serve_dashboard is True:
        raise ValueError("--serve-dashboard cannot be used with --no-save because there is no artifact directory to host.")
    dashboard_host = str(args.dashboard_host).strip()
    if not dashboard_host:
        raise ValueError("--dashboard-host cannot be empty.")
    dashboard_port = int(args.dashboard_port)
    if dashboard_port < 0 or dashboard_port > 65535:
        raise ValueError("--dashboard-port must be between 0 and 65535.")
    output_dir = args.output_dir
    if output_dir is None and not no_save:
        output_dir = default_live_output_dir()
    paper_strategies = parse_paper_strategies(args.paper_strategies)
    active_paper_strategy = str(args.active_paper_strategy).strip() or "official_80"
    if active_paper_strategy not in paper_strategies:
        paper_strategies = (*paper_strategies, active_paper_strategy)
    paper_exit_policies = parse_paper_exit_policies(args.paper_exit_policies)
    active_paper_exit_policy = str(args.active_paper_exit_policy).strip() or "normalize_dynamic_balanced"
    if active_paper_exit_policy not in paper_exit_policies:
        paper_exit_policies = (*paper_exit_policies, active_paper_exit_policy)
    cfg = LiveWatchConfig(
        duration_minutes=float(args.duration_minutes),
        refresh_seconds=max(0.05, float(args.refresh_seconds)),
        poll_orderbook_seconds=max(0.05, float(args.poll_orderbook_seconds)),
        favored_mid_threshold=float(args.favored_mid_threshold),
        near_thresholds=parse_thresholds(args.near_thresholds),
        underdog_ask_max=float(args.underdog_ask_max),
        max_seconds_from_start=float(args.max_seconds_from_start),
        min_time_remaining=float(args.min_time_remaining),
        output_dir=output_dir,
        no_save=no_save,
        debug=bool(args.debug),
        compact=bool(args.compact),
        terminal_mode=terminal_mode,
        show_warnings=bool(args.show_warnings),
        show_raw_logs=bool(args.show_raw_logs),
        warnings_summary_every_seconds=max(0.0, float(args.warnings_summary_every_seconds)),
        write_live_state=args.write_live_state,
        write_local_html=args.write_local_html,
        local_html_refresh_seconds=max(0.2, float(args.local_html_refresh_seconds)),
        write_final_report=args.write_final_report,
        serve_dashboard=args.serve_dashboard,
        dashboard_host=dashboard_host,
        dashboard_port=dashboard_port,
        open_dashboard=args.open_dashboard,
        persist_local_state=args.persist_local_state,
        local_state_dir=args.local_state_dir,
        monitoring_gap_threshold_seconds=max(0.0, float(args.monitoring_gap_threshold_seconds)),
        print_every_snapshot=bool(args.print_every_snapshot),
        gamma_base_url=str(args.gamma_base_url),
        clob_base_url=str(args.clob_base_url),
        rtds_sample_limit=int(args.rtds_sample_limit),
        paper_strategies=paper_strategies,
        paper_exit_policies=paper_exit_policies,
        active_paper_strategy=active_paper_strategy,
        active_paper_exit_policy=active_paper_exit_policy,
        paper_capital_per_signal=float(args.paper_capital_per_signal),
        paper_fill_mode=str(args.paper_fill_mode),
    )
    if cfg.open_dashboard is None:
        cfg.open_dashboard = cfg.should_serve_dashboard
    return cfg


def parse_paper_strategies(raw: str | Iterable[str]) -> tuple[str, ...]:
    if isinstance(raw, str):
        return tuple(part.strip() for part in raw.split(",") if part.strip())
    return tuple(str(part).strip() for part in raw if str(part).strip())


def parse_paper_exit_policies(raw: str | Iterable[str]) -> tuple[str, ...]:
    if isinstance(raw, str):
        policies = tuple(part.strip() for part in raw.split(",") if part.strip())
    else:
        policies = tuple(str(part).strip() for part in raw if str(part).strip())
    for policy in policies:
        exit_policy_spec(policy)
    return policies


def parse_thresholds(raw: str | Iterable[float]) -> tuple[float, ...]:
    if isinstance(raw, str):
        values = [part.strip() for part in raw.split(",") if part.strip()]
        return tuple(float(v) for v in values)
    return tuple(float(v) for v in raw)


def default_live_output_dir(now: datetime | None = None) -> Path:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return DEFAULT_AUTO_OUTPUT_DIR_BASE / f"live_auto_{now_utc.strftime('%Y%m%dT%H%M%SZ')}"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        cfg = config_from_args(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(cfg)
    return asyncio.run(run_live(cfg))


def configure_logging(cfg: LiveWatchConfig) -> None:
    """Keep terminal UX quiet by default while preserving explicit raw-log opt-in."""
    if cfg.show_raw_logs:
        logging.basicConfig(
            level=logging.DEBUG if cfg.debug else logging.INFO,
            format="%(levelname)s:%(name)s:%(message)s",
            force=True,
        )
        for logger_name in RAW_LOGGER_NAMES:
            logger = logging.getLogger(logger_name)
            logger.disabled = False
            logger.setLevel(logging.NOTSET)
            logger.propagate = True
        return

    logging.basicConfig(level=logging.CRITICAL, format="%(levelname)s:%(name)s:%(message)s", force=True)
    for logger_name in RAW_LOGGER_NAMES:
        logger = logging.getLogger(logger_name)
        logger.disabled = True
        logger.propagate = False


def start_dashboard_server(
    output_dir: Path,
    *,
    host: str = DEFAULT_DASHBOARD_HOST,
    port: int = DEFAULT_DASHBOARD_PORT,
    max_port_attempts: int = DEFAULT_DASHBOARD_PORT_ATTEMPTS,
) -> DashboardServer:
    """Start a daemon stdlib HTTP server rooted at output_dir.

    The default host is intentionally localhost-only. If the requested port is
    busy, the helper tries the next ports in sequence; port 0 keeps the usual OS
    ephemeral-port behavior for tests and smoke checks.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if port < 0 or port > 65535:
        raise ValueError("dashboard port must be between 0 and 65535")
    attempts = max(1, int(max_port_attempts))
    candidate_ports = [0] if port == 0 else list(range(port, min(65535, port + attempts - 1) + 1))
    handler = partial(DashboardHTTPRequestHandler, directory=str(output_dir))
    last_error: OSError | None = None
    for candidate_port in candidate_ports:
        try:
            server = DashboardHTTPServer((host, candidate_port), handler)
            break
        except OSError as exc:
            last_error = exc
    else:
        tried = f"{candidate_ports[0]}" if len(candidate_ports) == 1 else f"{candidate_ports[0]}..{candidate_ports[-1]}"
        raise OSError(f"could not bind dashboard server on {host}:{tried}") from last_error

    actual_port = int(server.server_address[1])
    url = dashboard_url(host, actual_port, f"/{DASHBOARD_LOCAL_LIVE_FILENAME}")
    thread = threading.Thread(target=server.serve_forever, name=f"crypto-5m-dashboard-{actual_port}", daemon=True)
    dashboard_server = DashboardServer(
        server=server,
        thread=thread,
        output_dir=output_dir,
        host=host,
        port=actual_port,
        url=url,
        dashboard_path=output_dir / DASHBOARD_JSON_FILENAME,
        local_dashboard_path=output_dir / DASHBOARD_LOCAL_LIVE_FILENAME,
    )
    thread.start()
    try:
        validate_dashboard_server(dashboard_server)
    except Exception:
        stop_dashboard_server(dashboard_server)
        raise
    return dashboard_server


def stop_dashboard_server(dashboard_server: DashboardServer | None, *, timeout: float = 2.0) -> None:
    """Stop the watcher-owned dashboard server and release its port."""
    if dashboard_server is None:
        return
    dashboard_server.shutdown(timeout=timeout)


def paper_signals_path(state_dir: Path) -> Path:
    return state_dir / PERSISTED_SIGNALS_FILENAME


def paper_positions_path(state_dir: Path) -> Path:
    return state_dir / PERSISTED_POSITIONS_FILENAME


def dashboard_state_path(state_dir: Path) -> Path:
    return state_dir / PERSISTED_DASHBOARD_STATE_FILENAME


def load_local_persistent_state(cfg: LiveWatchConfig, state: LiveWatchState, *, current_window: BTC5MMarketWindow, now_ms: int) -> dict[str, Any]:
    """Load lightweight local paper state and resume open paper trackers.

    This is dashboard support only. It never creates new fills or exits while the
    monitor was offline; it only restores the last locally observed paper rows
    and lets future live snapshots update still-open rows.
    """
    status = default_persistence_status(cfg, now_ms=now_ms)
    if not cfg.should_persist_local_state:
        state.persistence = status
        return status

    state_dir = Path(cfg.local_state_dir)
    dashboard_meta = read_json_file(dashboard_state_path(state_dir))
    position_rows = read_jsonl_file(paper_positions_path(state_dir))
    signal_rows = read_jsonl_file(paper_signals_path(state_dir))
    restored_rows: dict[str, PaperExitTradeRow] = {}
    for item in position_rows:
        raw_row = item.get("paper_exit_row") if isinstance(item.get("paper_exit_row"), dict) else item
        try:
            row = paper_exit_row_from_dict(raw_row)
        except Exception as exc:
            state.warning_counts[f"local_state_position_parse_failed:{type(exc).__name__}"] += 1
            continue
        restored_rows[row.trade_id] = row

    state.paper_exit_rows = list(restored_rows.values())
    state.active_paper_exit_trackers = [
        restore_paper_exit_tracker(row, fill_mode=cfg.paper_fill_mode)
        for row in state.paper_exit_rows
        if is_resumable_paper_position(row)
    ]
    for row in state.paper_exit_rows:
        if row.signal_type == "official_80":
            state.emitted_windows.add(row.market_slug)
        if row.signal_type.startswith("threshold_"):
            state.emitted_paper_strategy_signals.add(f"{row.market_slug}:{row.signal_type}")

    last_saved_ms = parse_persisted_timestamp_ms(dashboard_meta.get("last_updated_at") or dashboard_meta.get("last_updated_at_ms"))
    monitoring_gap = bool(last_saved_ms and (now_ms - last_saved_ms) / 1000.0 > cfg.monitoring_gap_threshold_seconds)
    if monitoring_gap:
        state.warning_counts["monitoring_gap_detected"] += 1

    status.update(
        {
            "enabled": True,
            "state_dir": str(state_dir),
            "schema_version": dashboard_meta.get("schema_version", LOCAL_STATE_SCHEMA_VERSION),
            "loaded": bool(position_rows or signal_rows or dashboard_meta),
            "saved_signals": len(signal_rows),
            "saved_positions": len(restored_rows),
            "open_resumed_positions": len(state.active_paper_exit_trackers),
            "last_saved_at": dashboard_meta.get("last_updated_at"),
            "last_saved_at_ms": last_saved_ms,
            "monitoring_gap": monitoring_gap,
            "monitoring_gap_message": "Monitoring gap detected. State was resumed locally, but offline market moves were not observed." if monitoring_gap else None,
            "active_strategy": cfg.active_paper_strategy,
            "active_exit_policy": cfg.active_paper_exit_policy,
            "current_window_id": current_window.market_slug,
        }
    )
    state.persistence = status
    return status


def default_persistence_status(cfg: LiveWatchConfig, *, now_ms: int | None = None) -> dict[str, Any]:
    return {
        "enabled": cfg.should_persist_local_state,
        "state_dir": str(cfg.local_state_dir),
        "schema_version": LOCAL_STATE_SCHEMA_VERSION,
        "loaded": False,
        "saved_signals": 0,
        "saved_positions": 0,
        "open_resumed_positions": 0,
        "last_saved_at": None,
        "last_saved_at_ms": None,
        "monitoring_gap": False,
        "monitoring_gap_message": None,
        "active_strategy": cfg.active_paper_strategy,
        "active_exit_policy": cfg.active_paper_exit_policy,
        "current_window_id": None,
    }


def maybe_write_local_persistent_state(cfg: LiveWatchConfig, state: LiveWatchState, *, current_window: BTC5MMarketWindow, now_ms: int) -> bool:
    if not cfg.should_persist_local_state:
        state.persistence = default_persistence_status(cfg, now_ms=now_ms)
        return False
    state_dir = Path(cfg.local_state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    signal_rows = persisted_signal_rows_from_paper_positions(state.paper_exit_rows)
    position_rows = [persisted_position_row(row) for row in sorted(state.paper_exit_rows, key=lambda row: (row.entry_ts_ms, row.trade_id))]
    last_updated_at = fmt_utc_ms(now_ms)
    dashboard_meta = {
        "schema_version": LOCAL_STATE_SCHEMA_VERSION,
        "last_updated_at": last_updated_at,
        "last_updated_at_ms": now_ms,
        "active_strategy": cfg.active_paper_strategy,
        "active_exit_policy": cfg.active_paper_exit_policy,
        "current_window_id": current_window.market_slug,
    }
    atomic_write_jsonl(paper_signals_path(state_dir), signal_rows)
    atomic_write_jsonl(paper_positions_path(state_dir), position_rows)
    atomic_write_json(dashboard_state_path(state_dir), dashboard_meta)
    previous_gap = bool((state.persistence or {}).get("monitoring_gap"))
    previous_message = (state.persistence or {}).get("monitoring_gap_message")
    previous_open_resumed = int((state.persistence or {}).get("open_resumed_positions") or 0)
    state.persistence = {
        "enabled": True,
        "state_dir": str(state_dir),
        "schema_version": LOCAL_STATE_SCHEMA_VERSION,
        "loaded": bool((state.persistence or {}).get("loaded")),
        "saved_signals": len(signal_rows),
        "saved_positions": len(position_rows),
        "open_resumed_positions": previous_open_resumed,
        "last_saved_at": last_updated_at,
        "last_saved_at_ms": now_ms,
        "monitoring_gap": previous_gap,
        "monitoring_gap_message": previous_message,
        "active_strategy": cfg.active_paper_strategy,
        "active_exit_policy": cfg.active_paper_exit_policy,
        "current_window_id": current_window.market_slug,
    }
    return True


def restore_paper_exit_tracker(row: PaperExitTradeRow, *, fill_mode: str) -> PaperExitTradeTracker:
    tracker = PaperExitTradeTracker.__new__(PaperExitTradeTracker)
    tracker.spec = exit_policy_spec(row.exit_policy)
    tracker.window_end_ms = inferred_window_end_ms(row)
    tracker.fill_mode = fill_mode
    tracker.row = row
    return tracker


def inferred_window_end_ms(row: PaperExitTradeRow) -> int | None:
    try:
        if row.time_remaining_seconds is not None and math.isfinite(float(row.time_remaining_seconds)):
            return int(round(row.signal_ts_ms + float(row.time_remaining_seconds) * 1000.0))
    except (TypeError, ValueError):
        return None
    return None


def is_resumable_paper_position(row: PaperExitTradeRow) -> bool:
    return row.fill_status == "filled" and not row.closed and row.exit_status == "open"


def paper_exit_row_from_dict(data: dict[str, Any]) -> PaperExitTradeRow:
    kwargs: dict[str, Any] = {}
    for field_def in dataclass_fields(PaperExitTradeRow):
        if field_def.name in data:
            kwargs[field_def.name] = data[field_def.name]
        elif field_def.default is not MISSING:
            kwargs[field_def.name] = field_def.default
        elif field_def.default_factory is not MISSING:  # type: ignore[attr-defined]
            kwargs[field_def.name] = field_def.default_factory()  # type: ignore[misc]
        else:
            raise ValueError(f"missing persisted paper position field: {field_def.name}")
    return PaperExitTradeRow(**kwargs)


def persisted_signal_rows_from_paper_positions(rows: Iterable[PaperExitTradeRow]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        signal = persisted_signal_row(row)
        by_id[signal["signal_id"]] = signal
    return [by_id[key] for key in sorted(by_id.keys())]


def persisted_signal_row(row: PaperExitTradeRow) -> dict[str, Any]:
    return {
        "signal_id": row.parent_signal_id,
        "window_id": row.market_slug,
        "timestamp": row.signal_ts_ms,
        "timestamp_utc": fmt_utc_ms(row.signal_ts_ms),
        "strategy": row.signal_type,
        "favored_side": row.favored_outcome,
        "favored_mid": None,
        "underdog_side": row.underdog_outcome,
        "underdog_bid": row.entry_bid,
        "underdog_ask": row.entry_ask,
        "top_ask_size": row.top_ask_size_at_entry,
        "fillable_notional": row.fillable_notional_at_top,
        "signal_status": signal_status_for_paper_row(row),
        "rejection_reason": row.no_exit_reason if row.fill_status != "filled" else None,
        "seconds_from_start": row.seconds_from_start,
        "seconds_to_end": row.time_remaining_seconds,
    }


def persisted_position_row(row: PaperExitTradeRow) -> dict[str, Any]:
    return {
        "position_id": row.trade_id,
        "signal_id": row.parent_signal_id,
        "window_id": row.market_slug,
        "strategy": row.signal_type,
        "exit_policy": row.exit_policy,
        "side": row.underdog_outcome,
        "entry_timestamp": row.entry_ts_ms,
        "entry_timestamp_utc": fmt_utc_ms(row.entry_ts_ms),
        "entry_ask": row.entry_ask,
        "contracts": row.contracts,
        "notional_usd": row.capital_allocated,
        "target_bid": row.dynamic_target_bid,
        "current_bid": row.current_bid,
        "exit_bid": row.exit_bid,
        "exit_timestamp": row.exit_ts_ms,
        "exit_timestamp_utc": fmt_utc_ms(row.exit_ts_ms),
        "status": row.exit_status,
        "fill_status": row.fill_status,
        "final_sim_pnl": paper_row_final_sim_pnl(row),
        "return_pct": paper_row_final_sim_return_pct(row),
        "paper_exit_row": row.to_dict(),
    }


def read_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def read_jsonl_file(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def atomic_write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")
    os.replace(tmp, path)


def parse_persisted_timestamp_ms(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            pass
        try:
            text = value.replace(" UTC", "+00:00")
            return int(datetime.fromisoformat(text).timestamp() * 1000)
        except ValueError:
            return None
    return None


def validate_dashboard_server(
    dashboard_server: DashboardServer,
    *,
    timeout: float = 1.0,
    required_markers: tuple[str, ...] = DASHBOARD_VALIDATION_MARKERS,
) -> None:
    """Validate that the modern self-contained dashboard is reachable and complete."""
    if dashboard_server.local_dashboard_path.name != DASHBOARD_LOCAL_LIVE_FILENAME:
        raise DashboardValidationError(f"Dashboard check failed: expected modern dashboard path {DASHBOARD_LOCAL_LIVE_FILENAME}")
    if not dashboard_server.local_dashboard_path.exists():
        raise DashboardValidationError(f"Dashboard check failed: missing {dashboard_server.local_dashboard_path}")
    try:
        with urllib.request.urlopen(dashboard_server.url, timeout=timeout) as response:
            status = int(getattr(response, "status", response.getcode()))
            body = response.read().decode("utf-8", errors="replace")
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise DashboardValidationError(f"Dashboard check failed: could not fetch {dashboard_server.url}: {exc}") from exc
    if status != 200:
        raise DashboardValidationError(f"Dashboard check failed: {dashboard_server.url} returned HTTP {status}")
    missing = [marker for marker in required_markers if marker not in body]
    if missing:
        raise DashboardValidationError(f"Dashboard check failed: {DASHBOARD_LOCAL_LIVE_FILENAME} missing markers: {', '.join(missing)}")


def start_dashboard_server_for_config(cfg: LiveWatchConfig) -> tuple[DashboardServer | None, str | None]:
    """Start, validate, and optionally open the local dashboard for a watcher config."""
    if not cfg.should_serve_dashboard or cfg.output_dir is None:
        return None, None
    try:
        dashboard_server = start_dashboard_server(cfg.output_dir, host=cfg.dashboard_host, port=cfg.dashboard_port)
    except (OSError, DashboardValidationError) as exc:
        return None, str(exc)
    if cfg.should_open_dashboard:
        webbrowser.open(dashboard_server.url)
    return dashboard_server, None


def dashboard_url(host: str, port: int, path: str = f"/{DASHBOARD_LOCAL_LIVE_FILENAME}") -> str:
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{url_host}:{int(port)}{path}"


async def run_live(cfg: LiveWatchConfig) -> int:
    gamma = GammaClient(cfg.gamma_base_url)
    clob = ClobOrderBookClient(cfg.clob_base_url)
    window = discover_btc_5m_window(gamma_client=gamma)
    startup_snapshot = fetch_market_snapshot(window, client=clob)

    observer_started_ms = int(time.time() * 1000)
    store = Crypto5MStore(cfg.output_dir) if cfg.should_save and cfg.output_dir is not None else None
    state = LiveWatchState(windows=[window], latest_snapshot=startup_snapshot, started_at_ms=observer_started_ms)
    add_warning_counts(state.warning_counts, window.warnings)
    if store is not None:
        store.write_window(window)
    load_local_persistent_state(cfg, state, current_window=window, now_ms=observer_started_ms)

    k_manager = KCaptureManager(observer_started_ms=observer_started_ms)
    k_manager.track_window(window, discovered_ms=observer_started_ms)
    k_manager.track_next_window_start(window.end_ts, end_ts=(window.end_ts + 300) if window.end_ts is not None else None, now_ms=observer_started_ms)

    rtds = RTDSCollector(sample_path=store.rtds_ticks_sample_path if store is not None else None, sample_limit=cfg.rtds_sample_limit)
    startup_k_diag = k_manager.diagnostic_for_window(window, now_ms=observer_started_ms)
    dashboard_path = ensure_dashboard_html(cfg)
    maybe_write_local_persistent_state(cfg, state, current_window=window, now_ms=observer_started_ms)
    maybe_write_live_state(cfg, window, startup_snapshot, startup_k_diag, rtds, state)
    dashboard_server, dashboard_server_error = start_dashboard_server_for_config(cfg)
    print_startup_header(
        cfg,
        window,
        startup_snapshot,
        startup_k_diag,
        dashboard_path=dashboard_path,
        dashboard_url=dashboard_server.url if dashboard_server is not None else None,
        dashboard_server_error=dashboard_server_error,
        state=state,
    )

    rtds_duration = cfg.duration_minutes * 60.0 if cfg.duration_minutes > 0 else 10 * 365 * 24 * 60 * 60.0
    rtds_task = asyncio.create_task(_consume_rtds(rtds, k_manager, rtds_duration))
    deadline = (time.monotonic() + cfg.duration_minutes * 60.0) if cfg.duration_minutes > 0 else None

    try:
        while deadline is None or time.monotonic() < deadline:
            now_ms = int(time.time() * 1000)
            previous_slug = window.market_slug
            window = await maybe_roll_window(cfg, gamma, window, state, store, k_manager, now_ms)
            rolled_window = window if window.market_slug != previous_slug else None
            try:
                snapshot = fetch_market_snapshot(window, client=clob)
            except Exception as exc:  # public read failures should not kill the run
                warning = f"orderbook_fetch_failed:{type(exc).__name__}"
                state.warning_counts[warning] += 1
                LOGGER.warning("Could not fetch BTC 5m orderbook snapshot for %s: %s", window.market_slug, exc)
                if rolled_window is not None:
                    emit_window_change_once(rolled_window, k_manager.diagnostic_for_window(rolled_window, now_ms=now_ms), state)
                    emit_data_note_once(rolled_window, state)
                await asyncio.sleep(cfg.poll_orderbook_seconds)
                continue

            annotate_snapshot_prices(snapshot, window, k_manager, rtds)
            state.latest_snapshot = snapshot
            state.snapshots.append(snapshot)
            add_warning_counts(state.warning_counts, snapshot.warnings)
            add_feed_warnings(state.warning_counts, snapshot, now_ms=snapshot.ts_ms)
            if store is not None:
                store.write_snapshot(snapshot)

            price_state = k_manager.price_state_for_window(window, now_ms=snapshot.ts_ms)
            signal = detect_early_overreaction(
                snapshot,
                window_start_ts=window.start_ts,
                window_end_ts=window.end_ts,
                price_state=price_state,
                config=cfg.overreaction_config(),
                emitted_window_keys=state.emitted_windows,
            )
            if signal is not None:
                state.signals.append(signal)
                state.active_trackers.append(SignalMarkoutTracker(signal, window_end_ts=window.end_ts))
                if "official_80" in cfg.paper_strategies:
                    state.active_paper_trackers.append(
                        ForwardPaperTracker(
                            signal,
                            signal_snapshot=snapshot,
                            k_status=snapshot.price_to_beat_status,
                            valid_k=snapshot.price_to_beat_status == "valid_k",
                            signal_type="official_80",
                            threshold_bucket="80",
                            window_end_ts=window.end_ts,
                            capital_per_signal=cfg.paper_capital_per_signal,
                            fill_mode=cfg.paper_fill_mode,
                        )
                    )
                    add_paper_exit_trackers_for_signal(
                        cfg,
                        signal,
                        snapshot,
                        state,
                        signal_type="official_80",
                        threshold_bucket="80",
                        source_type="official_80",
                        window_end_ts=window.end_ts,
                    )
                if store is not None:
                    store.write_signal(signal)

            maybe_add_threshold_paper_signals(cfg, window, snapshot, state)
            update_active_markouts(state, snapshot)
            update_active_paper_markouts(state, snapshot)
            k_diag = k_manager.diagnostic_for_window(window, now_ms=snapshot.ts_ms)
            maybe_write_local_persistent_state(cfg, state, current_window=window, now_ms=snapshot.ts_ms)
            maybe_write_live_state(cfg, window, snapshot, k_diag, rtds, state)
            maybe_render_live(cfg, window, snapshot, k_manager, rtds, state)
            if rolled_window is not None:
                emit_window_change_once(rolled_window, k_diag, state)
                emit_data_note_once(rolled_window, state)
            emit_k_captured_once(window, k_diag, state)
            if signal is not None:
                emit_signal_alert_once(signal, state)
            maybe_print_warning_summary(cfg, state)
            await asyncio.sleep(cfg.poll_orderbook_seconds)
    except KeyboardInterrupt:
        print("\nCtrl+C received; finalizing research artifacts...")
    finally:
        rtds_task.cancel()
        try:
            await rtds_task
        except asyncio.CancelledError:
            pass
        stop_dashboard_server(dashboard_server)

    maybe_write_local_persistent_state(cfg, state, current_window=window, now_ms=int(time.time() * 1000))
    summary = finalize_run(cfg, state, k_manager, rtds, store)
    print_end_summary(summary, cfg.output_dir if store is not None else None)
    return 0


async def maybe_roll_window(cfg: LiveWatchConfig, gamma: GammaClient, window: BTC5MMarketWindow, state: LiveWatchState, store: Crypto5MStore | None, k_manager: KCaptureManager, now_ms: int) -> BTC5MMarketWindow:
    if window.end_ts is None:
        return window
    k_manager.track_next_window_start(window.end_ts, end_ts=window.end_ts + 300, now_ms=now_ms)
    if now_ms / 1000.0 <= window.end_ts + 1:
        return window
    try:
        next_window = discover_btc_5m_window(gamma_client=gamma)
    except Exception as exc:
        state.warning_counts[f"window_roll_failed:{type(exc).__name__}"] += 1
        LOGGER.warning("Could not roll BTC 5m window yet: %s", exc)
        return window
    if next_window.market_slug == window.market_slug:
        return window
    state.windows.append(next_window)
    if store is not None:
        store.write_window(next_window)
    k_manager.track_window(next_window, discovered_ms=now_ms)
    k_manager.track_next_window_start(next_window.end_ts, end_ts=next_window.end_ts + 300 if next_window.end_ts is not None else None, now_ms=now_ms)
    add_warning_counts(state.warning_counts, next_window.warnings)
    return next_window


async def _consume_rtds(rtds: RTDSCollector, k_manager: KCaptureManager, duration_seconds: float) -> None:
    async for tick in rtds.ticks(max_duration_seconds=duration_seconds):
        if tick.source == "chainlink" and tick.symbol == "btc/usd":
            k_manager.ingest_tick(tick)


def annotate_snapshot_prices(snapshot: MarketSnapshot, window: BTC5MMarketWindow, k_manager: KCaptureManager, rtds: RTDSCollector | None) -> None:
    state = k_manager.price_state_for_window(window, now_ms=snapshot.ts_ms)
    diag = k_manager.diagnostic_for_window(window, now_ms=snapshot.ts_ms)
    snapshot.price_to_beat = state.k_price
    snapshot.price_to_beat_status = diag.k_status
    snapshot.btc_distance_bps = state.btc_distance_bps
    if rtds is None:
        return
    if rtds.latest.chainlink_btc_usd is not None:
        tick = rtds.latest.chainlink_btc_usd
        snapshot.chainlink_btc = tick.value
        snapshot.chainlink_ts_source = tick.timestamp_ms
        snapshot.chainlink_ts_recv = tick.received_ms
    if rtds.latest.binance_btcusdt is not None:
        tick = rtds.latest.binance_btcusdt
        snapshot.binance_btc = tick.value
        snapshot.binance_ts_source = tick.timestamp_ms
        snapshot.binance_ts_recv = tick.received_ms



def maybe_add_threshold_paper_signals(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState) -> list[ForwardPaperSignalRow]:
    """Emit one passive paper-only threshold signal per window/threshold.

    This intentionally does not call or modify the official detector. It only
    records the first observed early-window favored-mid crossing for configured
    threshold_* strategy ids.
    """
    created: list[ForwardPaperSignalRow] = []
    if not cfg.paper_strategies or window.start_ts is None:
        return created
    seconds_from_start = snapshot.ts_ms / 1000.0 - float(window.start_ts)
    time_remaining = (float(window.end_ts) - snapshot.ts_ms / 1000.0) if window.end_ts is not None else 0.0
    detector_cfg = cfg.overreaction_config()
    if not (detector_cfg.min_seconds_from_start <= seconds_from_start <= cfg.max_seconds_from_start):
        return created
    favored_outcome, favored_book, underdog_outcome, underdog_book = favored_underdog(snapshot)
    favored_mid = getattr(favored_book, "mid", None)
    if favored_mid is None:
        return created
    for strategy_id in cfg.paper_strategies:
        threshold = threshold_from_strategy_id(strategy_id)
        if threshold is None or float(favored_mid) < threshold:
            continue
        key = f"{window.market_slug}:{strategy_id}"
        if key in state.emitted_paper_strategy_signals:
            continue
        state.emitted_paper_strategy_signals.add(key)
        signal = threshold_paper_signal(
            window=window,
            snapshot=snapshot,
            strategy_id=strategy_id,
            threshold=threshold,
            favored_outcome=favored_outcome,
            favored_book=favored_book,
            underdog_outcome=underdog_outcome,
            underdog_book=underdog_book,
            seconds_from_start=seconds_from_start,
            time_remaining_seconds=time_remaining,
        )
        tracker = ForwardPaperTracker(
            signal,
            signal_snapshot=snapshot,
            k_status=snapshot.price_to_beat_status,
            valid_k=snapshot.price_to_beat_status == "valid_k",
            signal_type=strategy_id,
            source_type="paper_only_threshold",
            threshold_bucket=f"{int(round(threshold * 100)):02d}",
            window_end_ts=window.end_ts,
            capital_per_signal=cfg.paper_capital_per_signal,
            fill_mode=cfg.paper_fill_mode,
        )
        state.active_paper_trackers.append(tracker)
        add_paper_exit_trackers_for_signal(
            cfg,
            signal,
            snapshot,
            state,
            signal_type=strategy_id,
            source_type="paper_only_threshold",
            threshold_bucket=f"{int(round(threshold * 100)):02d}",
            window_end_ts=window.end_ts,
        )
        created.append(tracker.row)
    return created


def add_paper_exit_trackers_for_signal(
    cfg: LiveWatchConfig,
    signal: OverreactionSignal,
    snapshot: MarketSnapshot,
    state: LiveWatchState,
    *,
    signal_type: str,
    threshold_bucket: str | None,
    source_type: str | None,
    window_end_ts: int | None,
) -> list[PaperExitTradeTracker]:
    trackers = create_paper_exit_trackers_for_signal(
        signal,
        exit_policies=cfg.paper_exit_policies,
        signal_snapshot=snapshot,
        k_status=snapshot.price_to_beat_status,
        valid_k=snapshot.price_to_beat_status == "valid_k",
        signal_type=signal_type,
        source_type=source_type,
        threshold_bucket=threshold_bucket,
        window_end_ts=window_end_ts,
        capital_per_signal=cfg.paper_capital_per_signal,
        fill_mode=cfg.paper_fill_mode,
    )
    state.active_paper_exit_trackers.extend(trackers)
    return trackers


def threshold_from_strategy_id(strategy_id: str) -> float | None:
    if not strategy_id.startswith("threshold_"):
        return None
    raw = strategy_id.rsplit("_", 1)[-1]
    try:
        return float(raw) / 100.0
    except ValueError:
        return None


def threshold_paper_signal(
    *,
    window: BTC5MMarketWindow,
    snapshot: MarketSnapshot,
    strategy_id: str,
    threshold: float,
    favored_outcome: str,
    favored_book: Any,
    underdog_outcome: str,
    underdog_book: Any,
    seconds_from_start: float,
    time_remaining_seconds: float,
) -> OverreactionSignal:
    favored_token_id = window.up_token_id if favored_outcome == "Up" else window.down_token_id
    underdog_token_id = window.up_token_id if underdog_outcome == "Up" else window.down_token_id
    return OverreactionSignal(
        signal_id=f"{window.market_slug}:{strategy_id}:{snapshot.ts_ms}",
        event_slug=window.event_slug,
        market_slug=window.market_slug,
        condition_id=window.condition_id,
        signal_ts_ms=snapshot.ts_ms,
        seconds_from_start=seconds_from_start,
        time_remaining_seconds=time_remaining_seconds,
        favored_outcome=favored_outcome,
        favored_token_id=favored_token_id,
        favored_mid=float(getattr(favored_book, "mid", 0.0) or 0.0),
        underdog_outcome=underdog_outcome,
        underdog_token_id=underdog_token_id,
        underdog_bid=getattr(underdog_book, "best_bid", None),
        underdog_ask=getattr(underdog_book, "best_ask", None),
        underdog_mid=getattr(underdog_book, "mid", None),
        underdog_spread=getattr(underdog_book, "spread", None),
        underdog_top_ask_size=getattr(underdog_book, "top_ask_size", None),
        up_mid=snapshot.up.mid,
        down_mid=snapshot.down.mid,
        k_price=snapshot.price_to_beat,
        btc_price=snapshot.chainlink_btc,
        btc_distance_bps=snapshot.btc_distance_bps,
        reason=f"paper_only_threshold_cross:{strategy_id}:favored_mid>={threshold:.2f}",
        warnings=list(snapshot.warnings),
    )


def update_active_markouts(state: LiveWatchState, snapshot: MarketSnapshot) -> None:
    by_id = {m.signal_id: m for m in state.markouts}
    for tracker in state.active_trackers:
        if tracker.signal.market_slug != snapshot.market_slug:
            continue
        markout = tracker.update(snapshot)
        by_id[markout.signal_id] = markout
    state.markouts = list(by_id.values())


def update_active_paper_markouts(state: LiveWatchState, snapshot: MarketSnapshot) -> None:
    by_id = {row.signal_id: row for row in state.paper_rows}
    for tracker in state.active_paper_trackers:
        if tracker.row.market_slug != snapshot.market_slug:
            continue
        row = tracker.update(snapshot)
        by_id[row.signal_id] = row
    state.paper_rows = list(by_id.values())

    exit_by_id = {row.trade_id: row for row in state.paper_exit_rows}
    for tracker in state.active_paper_exit_trackers:
        if tracker.row.market_slug != snapshot.market_slug:
            continue
        row = tracker.update(snapshot)
        exit_by_id[row.trade_id] = row
    state.paper_exit_rows = list(exit_by_id.values())


def finalize_run(cfg: LiveWatchConfig, state: LiveWatchState, k_manager: KCaptureManager, rtds: RTDSCollector, store: Crypto5MStore | None) -> dict[str, Any]:
    ended_at_ms = int(time.time() * 1000)
    for warning in [*rtds.warnings, *rtds.latest.warnings]:
        state.warning_counts[str(warning)] += 1
    k_diagnostics = k_manager.diagnostics_for_windows(state.windows, now_ms=int(time.time() * 1000))
    if rtds.stats.chainlink_parse_errors and not rtds.stats.chainlink_ticks_parsed:
        for row in k_diagnostics:
            if not row.valid_k:
                row.parse_error = True
                row.chainlink_parse_errors = rtds.stats.chainlink_parse_errors
                row.k_status = "parse_error"
    extremes = build_early_window_extremes(state.windows, state.snapshots)
    near_misses = build_near_misses(extremes, config=cfg.overreaction_config(), thresholds=cfg.near_thresholds)
    summary = build_observer_summary(
        windows=state.windows,
        snapshots=state.snapshots,
        signals=state.signals,
        markouts=state.markouts,
        rtds_warnings=list(non_object_warning_counts(state).elements()),
        early_window_extremes=extremes,
        near_misses=near_misses,
        k_diagnostics=k_diagnostics,
        rtds_stats=rtds.stats,
    )
    paper_summary = summarize_paper_rows(state.paper_rows)
    paper_strategies = summarize_paper_strategies(state.paper_rows, strategy_ids=cfg.paper_strategies, current_ts_ms=ended_at_ms)
    paper_exit_summary = summarize_paper_exit_rows(
        state.paper_exit_rows,
        strategy_ids=cfg.paper_strategies,
        exit_policies=cfg.paper_exit_policies,
        current_ts_ms=ended_at_ms,
    )
    paper_strategy_exit_summary = summarize_paper_exit_strategies(
        state.paper_exit_rows,
        strategy_ids=cfg.paper_strategies,
        exit_policies=cfg.paper_exit_policies,
        current_ts_ms=ended_at_ms,
    )
    paper_summary["strategies"] = paper_strategies
    summary["forward_paper_markout"] = paper_summary
    summary["paper_strategies"] = paper_strategies
    summary["paper_exit_summary"] = paper_exit_summary
    summary["paper_strategy_exit_summary"] = paper_strategy_exit_summary
    summary["persistence"] = dict(state.persistence)
    if store is not None:
        for markout in state.markouts:
            store.write_markout(markout)
        store.write_forward_paper_signals(state.paper_rows)
        store.write_paper_summary(paper_summary)
        store.write_paper_strategy_summary(paper_strategies)
        store.write_paper_trades(state.paper_exit_rows)
        store.write_paper_exit_summary(paper_exit_summary)
        store.write_paper_strategy_exit_summary(paper_strategy_exit_summary)
        store.write_early_window_extremes(extremes)
        store.write_near_misses(near_misses)
        store.write_k_diagnostics(k_diagnostics)
        store.write_summary(summary)
    maybe_write_final_report(cfg, summary, state, k_diagnostics, extremes, near_misses, rtds, run_ended_ms=ended_at_ms)
    return summary


def object_warning_counts(state: LiveWatchState) -> Counter[str]:
    counter: Counter[str] = Counter()
    for obj in [*state.windows, *state.snapshots, *state.signals, *state.markouts]:
        add_warning_counts(counter, getattr(obj, "warnings", []) or [])
    return counter


def non_object_warning_counts(state: LiveWatchState) -> Counter[str]:
    """Warnings tracked only in live state, excluding warnings already on persisted objects.

    build_observer_summary() already counts warnings attached to windows,
    snapshots, signals, and markouts. The live state counter also includes
    those same snapshot warnings so the terminal block can show useful running
    totals. Subtract object warnings before passing state warnings as
    rtds_warnings, otherwise observer_summary.json double-counts them.
    """
    counter = Counter(state.warning_counts)
    counter.subtract(object_warning_counts(state))
    return Counter({key: value for key, value in counter.items() if value > 0})


def format_live_block(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, k_diag: Any, rtds: RTDSCollector | None, state: LiveWatchState) -> str:
    if cfg.is_compact:
        return format_compact_live_block(cfg, window, snapshot, k_diag, rtds, state)
    return format_full_live_block(cfg, window, snapshot, k_diag, rtds, state)


def format_compact_live_block(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, k_diag: Any, rtds: RTDSCollector | None, state: LiveWatchState) -> str:
    now_s = snapshot.ts_ms / 1000.0
    seconds_from_start = (now_s - window.start_ts) if window.start_ts is not None else None
    time_remaining = (window.end_ts - now_s) if window.end_ts is not None else None
    favored_side, favored_book, underdog_side, underdog_book = favored_underdog(snapshot)
    lines: list[str] = []
    lines.append(f"BTC 5m Overreaction Monitor | RESEARCH ONLY | {fmt_utc_ms(snapshot.ts_ms)}")
    lines.append("")
    lines.append("Window")
    lines.append(f"  Slug: {window.market_slug}")
    lines.append(
        f"  Start: {fmt_utc_ts(window.start_ts)} | End: {fmt_utc_ts(window.end_ts)} | "
        f"At: +{fmt_whole_seconds(seconds_from_start)} | Remaining: {fmt_whole_seconds(time_remaining)}"
    )
    lines.append(
        f"  K: {fmt_float(snapshot.price_to_beat, 2)} | Status: {getattr(k_diag, 'k_status', snapshot.price_to_beat_status)} | "
        f"K source: {fmt_utc_ms(getattr(k_diag, 'k_source_ts_ms', None))}"
    )
    lines.append("")
    lines.append("Polymarket table")
    lines.append("  Outcome     Bid     Ask     Mid  Spread   AskSz")
    lines.append(format_compact_book_row("Up", snapshot.up))
    lines.append(format_compact_book_row("Down", snapshot.down))
    lines.append(f"  Mid sum: {fmt_float(snapshot.synthetic_mid_sum, 3)} {mid_sum_warning(snapshot.synthetic_mid_sum)}")
    lines.append("")
    lines.append("State")
    lines.append(
        f"  Chainlink BTC: {fmt_float(snapshot.chainlink_btc, 2)} | Binance BTC: {fmt_float(snapshot.binance_btc, 2)} | "
        f"BTC distance: {fmt_float(snapshot.btc_distance_bps, 2)} bps"
    )
    lines.append(
        f"  Favored: {favored_side} mid={fmt_float(getattr(favored_book, 'mid', None), 3)} | "
        f"Underdog: {underdog_side} bid={fmt_float(getattr(underdog_book, 'best_bid', None), 3)} "
        f"ask={fmt_float(getattr(underdog_book, 'best_ask', None), 3)}"
    )
    lines.append(format_feed_line(snapshot, k_diag, rtds, compact=True))
    lines.append("")
    lines.append("Early thresholds first 60s")
    lines.append(f"  Current favored mid: {fmt_float(getattr(favored_book, 'mid', None), 3)} | {format_threshold_progress(cfg, getattr(favored_book, 'mid', None))}")
    lines.append(f"  {format_near_miss_line(cfg, window, snapshot, state)}")
    lines.append("")
    lines.append("Official signal gate")
    lines.extend(format_gate_lines(cfg, window, snapshot, state))
    lines.append("")
    lines.append("Signals/Active markouts")
    lines.extend(format_signal_state_lines(state))
    lines.append("")
    lines.extend(format_paper_strategy_lines(state, cfg.paper_strategies, current_ts_ms=snapshot.ts_ms))
    lines.append("")
    lines.append("Data quality")
    lines.extend(format_data_quality_lines(cfg, snapshot, state))
    return "\n".join(lines)


def format_full_live_block(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, k_diag: Any, rtds: RTDSCollector | None, state: LiveWatchState) -> str:
    now_s = snapshot.ts_ms / 1000.0
    seconds_from_start = (now_s - window.start_ts) if window.start_ts is not None else None
    time_remaining = (window.end_ts - now_s) if window.end_ts is not None else None
    favored_side, favored_book, underdog_side, underdog_book = favored_underdog(snapshot)
    lines: list[str] = []
    lines.append(f"BTC 5m Overreaction Monitor | RESEARCH ONLY | {fmt_utc_ms(snapshot.ts_ms)} | FULL")
    lines.append(f"Window: {window.market_slug} | start+{fmt_whole_seconds(seconds_from_start)} | remaining {fmt_whole_seconds(time_remaining)}")
    lines.append(f"Condition: {window.condition_id}")
    lines.append(f"Tokens: Up={window.up_token_id} Down={window.down_token_id}")
    lines.append(format_feed_line(snapshot, k_diag, rtds))
    lines.append("")
    lines.append("Books:")
    lines.append("Side   Token        Bid     Ask     Mid   Spread  AskSize")
    lines.append(format_book_row("Up", snapshot.up))
    lines.append(format_book_row("Down", snapshot.down))
    lines.append(f"Mid sum: {fmt_float(snapshot.synthetic_mid_sum, 4)} {mid_sum_warning(snapshot.synthetic_mid_sum)}")
    lines.append(f"Active favored: {favored_side} mid={fmt_float(getattr(favored_book, 'mid', None), 3)} | underdog: {underdog_side} ask={fmt_float(getattr(underdog_book, 'best_ask', None), 3)}")
    lines.append("")
    lines.append("Early-window thresholds:")
    for threshold in cfg.near_thresholds:
        crossed = favored_book is not None and favored_book.mid is not None and favored_book.mid >= threshold
        lines.append(f"  >= {threshold:.2f}: {'CROSSED' if crossed else 'below'}")
    lines.append(
        f"Official gate: favored_mid>={cfg.favored_mid_threshold:.2f}, underdog_ask<={cfg.underdog_ask_max:.2f}, "
        f"start<={cfg.max_seconds_from_start:.0f}s, remaining>={cfg.min_time_remaining:.0f}s"
    )
    lines.extend(f"  {line}" for line in zero_signal_reasons(cfg, window, snapshot, state))
    lines.append("")
    lines.append("Signals / active markouts:")
    lines.extend(format_signal_state_lines(state))
    lines.append("")
    lines.extend(format_paper_strategy_lines(state, cfg.paper_strategies, current_ts_ms=snapshot.ts_ms))
    lines.append("")
    lines.append(format_active_markouts(state.markouts))
    lines.append(format_warning_counts(state.warning_counts, verbose=True))
    return "\n".join(lines)


def render_live(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, k_manager: KCaptureManager, rtds: RTDSCollector, state: LiveWatchState) -> None:
    diag = k_manager.diagnostic_for_window(window, now_ms=snapshot.ts_ms)
    block = format_live_block(cfg, window, snapshot, diag, rtds, state)
    if not cfg.print_every_snapshot and should_clear_screen():
        print("\033[2J\033[H", end="")
    print(block)
    sys.stdout.flush()


def should_render_live(cfg: LiveWatchConfig, state: LiveWatchState, *, now_monotonic: float | None = None) -> bool:
    now = time.monotonic() if now_monotonic is None else now_monotonic
    if state.last_render_monotonic is None:
        return True
    return now - state.last_render_monotonic >= cfg.refresh_seconds


def maybe_render_live(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, k_manager: KCaptureManager, rtds: RTDSCollector, state: LiveWatchState, *, now_monotonic: float | None = None) -> bool:
    now = time.monotonic() if now_monotonic is None else now_monotonic
    if not should_render_live(cfg, state, now_monotonic=now):
        return False
    render_live(cfg, window, snapshot, k_manager, rtds, state)
    state.last_render_monotonic = now
    return True


def should_clear_screen() -> bool:
    return bool(sys.stdout.isatty() and os.environ.get("TERM") not in {None, "", "dumb"})


def print_startup_header(
    cfg: LiveWatchConfig,
    window: BTC5MMarketWindow,
    snapshot: MarketSnapshot,
    k_diag: Any | None = None,
    *,
    dashboard_path: Path | None = None,
    dashboard_url: str | None = None,
    dashboard_server_error: str | None = None,
    state: LiveWatchState | None = None,
) -> None:
    print("watch_crypto_5m_overreaction_live.py")
    print("PAPER/RESEARCH ONLY. No wallet, no auth, no keys, no orders, no broker, no real trading. Sim paper PnL diagnostics only.")
    print(f"Config: duration_minutes={cfg.duration_minutes} refresh_seconds={cfg.refresh_seconds} poll_orderbook_seconds={cfg.poll_orderbook_seconds}")
    print(f"Config: favored_mid_threshold={cfg.favored_mid_threshold} near_thresholds={','.join(f'{x:.2f}' for x in cfg.near_thresholds)} underdog_ask_max={cfg.underdog_ask_max}")
    print(
        f"Config: max_seconds_from_start={cfg.max_seconds_from_start} min_time_remaining={cfg.min_time_remaining} "
        f"terminal_mode={cfg.terminal_mode} show_warnings={cfg.show_warnings} show_raw_logs={cfg.show_raw_logs} "
        f"warnings_summary_every_seconds={cfg.warnings_summary_every_seconds} print_every_snapshot={cfg.print_every_snapshot}"
    )
    print(f"Output dir: {cfg.output_dir if cfg.should_save else 'not saving (--output-dir omitted or --no-save)'}")
    print(f"Persistent local state: {'ON' if cfg.should_persist_local_state else 'OFF'}")
    if cfg.should_persist_local_state:
        print(f"  state dir: {cfg.local_state_dir}")
        if state is not None and state.persistence:
            print(
                f"  loaded signals={state.persistence.get('saved_signals', 0)} "
                f"positions={state.persistence.get('saved_positions', 0)} "
                f"open_resumed={state.persistence.get('open_resumed_positions', 0)}"
            )
            if state.persistence.get("monitoring_gap_message"):
                print(f"  {state.persistence['monitoring_gap_message']}")
    print("Current market:")
    print(f"  slug:        {window.market_slug}")
    print(f"  conditionId: {window.condition_id}")
    print(f"  tokens:      Up={window.up_token_id} Down={window.down_token_id}")
    print(f"  window:      {fmt_utc_ts(window.start_ts)} -> {fmt_utc_ts(window.end_ts)}")
    print(f"  K status:    {getattr(k_diag, 'k_status', snapshot.price_to_beat_status) if k_diag is not None else snapshot.price_to_beat_status}")
    print("Next market:")
    print(f"  slug:        {next_window_slug(window)}")
    print("  conditionId/tokens: pending discovery at window change")
    if state is not None:
        emit_data_note_once(window, state)
    elif has_gamma_duration_inconsistency(window):
        print(DATA_NOTE_GAMMA_DURATION)
    if cfg.should_write_local_html and cfg.output_dir is not None:
        print("Modern live PnL dashboard local file fallback:")
        print(f"  open {cfg.output_dir / DASHBOARD_LOCAL_LIVE_FILENAME}")
    if dashboard_url is not None:
        print(f"Dashboard URL: {dashboard_url}")
        if cfg.should_open_dashboard:
            print("Dashboard auto-open: enabled (default; use --no-open-dashboard to disable).")
        else:
            print("Dashboard auto-open: disabled (--no-open-dashboard).")
    elif dashboard_server_error:
        print(f"Dashboard check failed: {dashboard_server_error}")
    elif dashboard_path is not None and dashboard_path.exists() and cfg.serve_dashboard is False:
        print("Dashboard serving: disabled (--no-serve-dashboard).")


def print_end_summary(summary: dict[str, Any], output_dir: Path | None) -> None:
    print_console_summary(summary)
    print(format_end_summary(summary))
    if output_dir is not None:
        print(f"Artifacts written under: {output_dir}")
        report_path = output_dir / "report_local.html"
        if report_path.exists():
            print(f"Local final report: open {report_path}")
    else:
        print("Artifacts not saved.")


def format_end_summary(summary: dict[str, Any]) -> str:
    lines = ["\nLive watch end summary"]
    lines.append(f"  signals: {summary.get('n_signals', 0)}")
    if summary.get("n_signals", 0) == 0:
        lines.append(f"  zero-signal reason: {summary.get('main_zero_signal_reason', 'no_near_miss_diagnostics')}")
    else:
        lines.append(f"  signals by underdog: {summary.get('signals_by_underdog', {})}")
        lines.append(f"  recovered +5c/+10c: {summary.get('recovered_05_count', 0)} / {summary.get('recovered_10_count', 0)}")
        paper = ((summary.get("forward_paper_markout") or {}).get("overall") or {})
        lines.append(f"  forward paper +5c/+10c WR: {paper.get('win_rate_plus_05c')} / {paper.get('win_rate_plus_10c')} (entry ask -> future bid)")
    paper_exit = ((summary.get("paper_exit_summary") or {}).get("overall") or {})
    if paper_exit:
        lines.append(
            "  explicit paper exits: "
            f"trades={paper_exit.get('trades_count', 0)} normalized={paper_exit.get('normalized_trades', 0)} "
            f"no_exit={paper_exit.get('no_exit_trades', 0)} hit_rate={paper_exit.get('hit_rate')} "
            f"WR_closed={paper_exit.get('win_rate')} realized={paper_exit.get('total_realized_sim_pnl')}"
        )
    lines.append(f"  snapshots: {summary.get('n_snapshots', 0)}")
    lines.append(f"  warnings: {sum((summary.get('warning_counts') or {}).values())}")
    return "\n".join(lines)


def format_signal_alert(signal: OverreactionSignal | None, markout: SignalMarkout | None = None) -> list[str]:
    if signal is None:
        return ["Official signal: none"]
    banner = "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
    lines = [banner, "!!! OFFICIAL SIGNAL ALERT | RESEARCH ONLY !!!", banner]
    lines.append(f"Window: {signal.market_slug}")
    lines.append(f"Time: {fmt_utc_ms(signal.signal_ts_ms)}")
    lines.append(f"At/Remaining: +{fmt_whole_seconds(signal.seconds_from_start)} / {fmt_whole_seconds(signal.time_remaining_seconds)}")
    lines.append(
        f"Favored/Underdog: {signal.favored_outcome} mid={signal.favored_mid:.3f} / "
        f"{signal.underdog_outcome} bid={fmt_float(signal.underdog_bid, 3)} ask={fmt_float(signal.underdog_ask, 3)}"
    )
    lines.append(
        f"K: {fmt_float(signal.k_price, 2)} | Chainlink BTC: {fmt_float(signal.btc_price, 2)} | "
        f"BTC distance: {fmt_float(signal.btc_distance_bps, 2)} bps"
    )
    lines.append(f"Reason: {signal.reason}")
    lines.append("Tracking underdog recovery now.")
    if markout is not None and markout.signal_id == signal.signal_id:
        lines.append(
            f"Recovery markout: current={fmt_float(markout.final_bid, 3)} max={fmt_float(markout.max_bid_before_end, 3)} "
            f"recovery +5c={yes_no(markout.recovered_05)} recovery +10c={yes_no(markout.recovered_10)} reached 0.30={yes_no(markout.reached_30)}"
        )
    lines.append("Forward paper markout uses underdog ASK entry and future underdog BID exits; Sim Paper PnL is fixed-dollar/research-only, not real execution.")
    lines.append(banner)
    return lines


def format_active_markouts(markouts: list[SignalMarkout]) -> str:
    if not markouts:
        return "Active markouts: none"
    chunks = []
    for markout in markouts[-3:]:
        chunks.append(
            f"{markout.signal_id}: behavioral recovery markout underdog={markout.underdog_outcome} "
            f"current_bid={fmt_float(markout.final_bid, 3)} max_bid={fmt_float(markout.max_bid_before_end, 3)} "
            f"worst_bid={fmt_float(markout.worst_bid, 3)} recovery +5c={yes_no(markout.recovered_05)} "
            f"recovery +10c={yes_no(markout.recovered_10)} reached 0.30={yes_no(markout.reached_30)}"
        )
    return "Active markouts: " + " | ".join(chunks)


def format_warning_counts(counter: Counter[str], *, verbose: bool = False) -> str:
    if not counter:
        return "Warnings counted: none"
    if not verbose:
        return f"Warnings counted: {sum(counter.values())} (suppressed; use --show-warnings for summary)"
    display_counter: Counter[str] = Counter()
    for key, value in counter.items():
        display_counter[display_warning_key(key)] += value
    top = ", ".join(f"{key}={value}" for key, value in display_counter.most_common(8))
    return f"Warning summary: {sum(counter.values())} counted ({top})"


def format_feed_line(snapshot: MarketSnapshot, k_diag: Any, rtds: RTDSCollector | None, *, compact: bool = False) -> str:
    latest_age = None
    if snapshot.chainlink_ts_source is not None:
        latest_age = max(0.0, (snapshot.ts_ms - snapshot.chainlink_ts_source) / 1000.0)
    if compact:
        return (
            f"  RTDS: Chainlink ticks={rtds.stats.chainlink_ticks_parsed if rtds is not None else 0} | "
            f"Chainlink age={fmt_whole_seconds(latest_age)} | K status={getattr(k_diag, 'k_status', snapshot.price_to_beat_status)}"
        )
    return (
        f"BTC feed: Chainlink={fmt_float(snapshot.chainlink_btc, 2)} age={fmt_seconds(latest_age)} "
        f"Binance={fmt_float(snapshot.binance_btc, 2)} K={fmt_float(snapshot.price_to_beat, 2)} "
        f"K_status={getattr(k_diag, 'k_status', snapshot.price_to_beat_status)} distance={fmt_float(snapshot.btc_distance_bps, 2)}bps "
        f"RTDS ticks={rtds.stats.chainlink_ticks_parsed if rtds is not None else 0}"
    )


def format_compact_book_row(side: str, book: Any) -> str:
    return (
        f"  {side:<8} {fmt_float(getattr(book, 'best_bid', None), 3):>6} "
        f"{fmt_float(getattr(book, 'best_ask', None), 3):>7} {fmt_float(getattr(book, 'mid', None), 3):>7} "
        f"{fmt_float(getattr(book, 'spread', None), 3):>7} {fmt_float(getattr(book, 'top_ask_size', None), 2):>7}"
    )


def format_threshold_progress(cfg: LiveWatchConfig, favored_mid: float | None) -> str:
    chunks: list[str] = []
    for threshold in cfg.near_thresholds:
        crossed = favored_mid is not None and favored_mid >= threshold
        chunks.append(f">={threshold:.2f}:{'YES' if crossed else 'no'}")
    return "Thresholds " + " ".join(chunks)


def format_near_miss_line(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState) -> str:
    max_mid = max_favored_mid_first_60s(window, state)
    if max_mid is None:
        return "Near miss: none"
    crossed = [threshold for threshold in cfg.near_thresholds if max_mid >= threshold]
    crossed_text = ", ".join(f">={threshold:.2f}" for threshold in crossed) if crossed else "none"
    reason = zero_signal_reasons(cfg, window, snapshot, state)[0]
    return f"Near miss: max favored first 60s={fmt_float(max_mid, 3)} | closest thresholds crossed={crossed_text} | zero-signal reason={reason}"


def max_favored_mid_first_60s(window: BTC5MMarketWindow, state: LiveWatchState) -> float | None:
    if window.start_ts is None:
        return None
    values: list[float] = []
    for snap in state.snapshots:
        if snap.market_slug != window.market_slug:
            continue
        seconds_from_start = snap.ts_ms / 1000.0 - float(window.start_ts)
        if 0 <= seconds_from_start <= 60:
            favored_side, favored_book, _, _ = favored_underdog(snap)
            _ = favored_side
            if getattr(favored_book, "mid", None) is not None:
                values.append(float(favored_book.mid))
    return max(values) if values else None


def format_gate_lines(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState) -> list[str]:
    gate = build_signal_gate_status(cfg, window, snapshot, state)
    return [f"  {row['name']}: {row['status']} ({row['detail']})" for row in gate]


def build_signal_gate_status(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState) -> list[dict[str, str]]:
    detector_cfg = cfg.overreaction_config()
    now_s = snapshot.ts_ms / 1000.0
    seconds_from_start = (now_s - float(window.start_ts)) if window.start_ts is not None else None
    time_remaining = (float(window.end_ts) - now_s) if window.end_ts is not None else None
    _, favored_book, _, underdog_book = favored_underdog(snapshot)
    favored_mid = getattr(favored_book, "mid", None)
    underdog_ask = getattr(underdog_book, "best_ask", None)
    underdog_spread = getattr(underdog_book, "spread", None)
    underdog_ask_size = getattr(underdog_book, "top_ask_size", None)
    return [
        gate_row("start seconds", seconds_from_start is not None and detector_cfg.min_seconds_from_start <= seconds_from_start <= cfg.max_seconds_from_start, f"{fmt_whole_seconds(seconds_from_start)} in [{detector_cfg.min_seconds_from_start:.0f}s,{cfg.max_seconds_from_start:.0f}s]"),
        gate_row("remaining", time_remaining is None or time_remaining >= cfg.min_time_remaining, f"{fmt_whole_seconds(time_remaining)} >= {cfg.min_time_remaining:.0f}s"),
        gate_row("favored_mid", favored_mid is not None and favored_mid >= cfg.favored_mid_threshold, f"{fmt_float(favored_mid, 3)} >= {cfg.favored_mid_threshold:.3f}"),
        gate_row("underdog_ask", underdog_ask is not None and underdog_ask <= cfg.underdog_ask_max, f"{fmt_float(underdog_ask, 3)} <= {cfg.underdog_ask_max:.3f}"),
        gate_row("underdog_spread", underdog_spread is not None and underdog_spread <= detector_cfg.max_underdog_spread, f"{fmt_float(underdog_spread, 3)} <= {detector_cfg.max_underdog_spread:.3f}"),
        gate_row("underdog_ask_size", underdog_ask_size is not None and underdog_ask_size >= detector_cfg.min_top_ask_size, f"{fmt_float(underdog_ask_size, 2)} >= {detector_cfg.min_top_ask_size:.2f}"),
        gate_row("one signal/window", not any(signal.market_slug == window.market_slug for signal in state.signals), "unused" if not any(signal.market_slug == window.market_slug for signal in state.signals) else "already emitted"),
    ]


def gate_row(name: str, passed: bool, detail: str) -> dict[str, str]:
    return {"name": name, "status": "PASS" if passed else "WAIT", "detail": detail}


def zero_signal_reasons(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState) -> list[str]:
    if any(signal.market_slug == window.market_slug for signal in state.signals):
        return ["signals_detected"]
    detector_cfg = cfg.overreaction_config()
    if window.start_ts is None:
        return ["missing_window_start"]
    now_s = snapshot.ts_ms / 1000.0
    seconds_from_start = now_s - float(window.start_ts)
    if seconds_from_start < detector_cfg.min_seconds_from_start:
        return ["before_min_seconds_from_start"]
    if seconds_from_start > cfg.max_seconds_from_start:
        return ["outside_first_60s"]
    if window.end_ts is not None and (float(window.end_ts) - now_s) < cfg.min_time_remaining:
        return ["insufficient_time_remaining"]
    _, favored_book, _, underdog_book = favored_underdog(snapshot)
    if favored_book is None or getattr(favored_book, "mid", None) is None:
        return ["missing_favored_mid"]
    if favored_book.mid < cfg.favored_mid_threshold:
        return ["favored_mid_below_threshold"]
    if underdog_book is None or getattr(underdog_book, "best_ask", None) is None:
        return ["missing_underdog_ask"]
    if underdog_book.best_ask > cfg.underdog_ask_max:
        return ["underdog_ask_above_max"]
    if getattr(underdog_book, "spread", None) is None:
        return ["missing_underdog_spread"]
    if underdog_book.spread > detector_cfg.max_underdog_spread:
        return ["underdog_spread_above_max"]
    if getattr(underdog_book, "top_ask_size", None) is None:
        return ["missing_underdog_ask_size"]
    if underdog_book.top_ask_size < detector_cfg.min_top_ask_size:
        return ["underdog_ask_size_below_min"]
    return ["gate_passed_waiting_for_detector"]



def format_paper_strategy_lines(state: LiveWatchState, strategy_ids: Iterable[str] | None = None, *, current_ts_ms: int | None = None) -> list[str]:
    exit_rows = summarize_paper_exit_strategies(state.paper_exit_rows, strategy_ids=strategy_ids, current_ts_ms=current_ts_ms)
    lines = ["Paper strategies — Final Sim PnL, Fixed $100/filled position (entry ASK -> exit/current BID; simulated only):"]
    lines.append("  Strategy × Exit Policy")
    lines.append("  Strategy       Exit           Pos Open Norm NoExit Reject HitRate SimWR FinalPnL Target")
    for row in [r for r in exit_rows if r.get("total_trades")][:8]:
        lines.append(
            f"  {row['strategy_id']:<13} {str(row['exit_policy']):<13} {row.get('filled_positions', 0):>3} "
            f"{row.get('open_positions', 0):>4} {row.get('normalized_positions', 0):>4} {row.get('no_exit_positions', 0):>6} "
            f"{row.get('rejected_attempts', 0):>6} {fmt_pct(row.get('hit_rate')):>7} {fmt_pct(row.get('sim_win_rate')):>5} "
            f"{fmt_money(row.get('total_final_sim_pnl')):>8} {str(row.get('current_target') or 'n/a')[:18]}"
        )
    if not any(r.get("total_trades") for r in exit_rows):
        lines.append("  No explicit exit-policy paper trades yet.")
    return lines


def format_signal_state_lines(state: LiveWatchState) -> list[str]:
    lines: list[str] = []
    if not state.signals:
        lines.append("  Official signals: none")
    else:
        latest = state.signals[-1]
        lines.append(
            f"  Latest signal: {latest.favored_outcome}->{latest.underdog_outcome} at +{fmt_whole_seconds(latest.seconds_from_start)} "
            f"| reason={latest.reason} | tracking recovery"
        )
    if not state.markouts:
        lines.append("  Active markouts: none")
        return lines
    lines.append("  Active recovery markouts (behavioral; no PnL):")
    for markout in state.markouts[-3:]:
        lines.append(
            f"    {markout.underdog_outcome}: start_bid={fmt_float(markout.signal_underdog_bid, 3)} "
            f"current_bid={fmt_float(markout.final_bid, 3)} max_bid={fmt_float(markout.max_bid_before_end, 3)} "
            f"worst_bid={fmt_float(markout.worst_bid, 3)} recovery +5c={yes_no(markout.recovered_05)} "
            f"recovery +10c={yes_no(markout.recovered_10)} reached 0.30={yes_no(markout.reached_30)}"
        )
    if state.paper_rows:
        lines.append("  Forward paper markout (Sim Paper PnL; Fixed $100/signal; simulated only):")
        for row in state.paper_rows[-3:]:
            lines.append(
                f"    {row.underdog_outcome}: entry_ask={fmt_float(row.entry_ask, 3)} "
                f"current_bid={fmt_float(row.final_exit_bid_before_close, 3)} max_bid={fmt_float(row.max_exit_bid_after_entry, 3)} "
                f"contracts={fmt_float(row.contracts, 2)} value={fmt_money(row.current_value)} pnl={fmt_money(row.live_paper_pnl)} "
                f"ret={fmt_pct_points(row.live_paper_return_pct)} fill={row.fill_status} +5c={yes_no(row.hit_plus_05c)} +10c={yes_no(row.hit_plus_10c)}"
            )
    return lines


def format_data_quality_lines(cfg: LiveWatchConfig, snapshot: MarketSnapshot, state: LiveWatchState) -> list[str]:
    feed_warnings = stale_feed_warnings(snapshot, now_ms=snapshot.ts_ms)
    feed_status = "OK" if not feed_warnings else ",".join(display_warning_key(warning) for warning in feed_warnings)
    return [
        f"  Book sanity: mid_sum={fmt_float(snapshot.synthetic_mid_sum, 3)} {mid_sum_warning(snapshot.synthetic_mid_sum)} | Feed={feed_status}",
        f"  {format_warning_counts(state.warning_counts, verbose=cfg.show_warnings)}",
        f"  Raw Python logs: {'shown (--show-raw-logs)' if cfg.show_raw_logs else 'suppressed by default'}",
    ]


def display_warning_key(key: str) -> str:
    text = str(key)
    if has_gamma_duration_warning_text(text):
        return "gamma_duration_inconsistent_handled"
    return text.replace(" ", "_")


def emit_signal_alert_once(signal: OverreactionSignal, state: LiveWatchState) -> bool:
    if signal.signal_id in state.emitted_signal_alerts:
        return False
    print("\n".join(format_signal_alert(signal, state.markouts[-1] if state.markouts else None)))
    state.emitted_signal_alerts.add(signal.signal_id)
    return True


def emit_window_change_once(window: BTC5MMarketWindow, k_diag: Any | None, state: LiveWatchState) -> bool:
    if window.market_slug in state.emitted_window_messages:
        return False
    print(format_window_change(window, k_diag))
    state.emitted_window_messages.add(window.market_slug)
    return True


def format_window_change(window: BTC5MMarketWindow, k_diag: Any | None) -> str:
    return (
        "\nNew BTC 5m window: "
        f"slug={window.market_slug} start={fmt_utc_ts(window.start_ts)} end={fmt_utc_ts(window.end_ts)} "
        f"K_status={getattr(k_diag, 'k_status', 'unknown')} conditionId={window.condition_id} "
        f"tokens Up={window.up_token_id} Down={window.down_token_id}"
    )


def emit_k_captured_once(window: BTC5MMarketWindow, k_diag: Any | None, state: LiveWatchState) -> bool:
    if k_diag is None or not getattr(k_diag, "valid_k", False):
        return False
    key = f"{window.market_slug}:{getattr(k_diag, 'k_source_ts_ms', None)}:{getattr(k_diag, 'price_to_beat', None)}"
    if key in state.emitted_k_captures:
        return False
    print(
        "K captured: "
        f"window={window.market_slug} K={fmt_float(getattr(k_diag, 'price_to_beat', None), 2)} "
        f"source_ts={fmt_utc_ms(getattr(k_diag, 'k_source_ts_ms', None))}"
    )
    state.emitted_k_captures.add(key)
    return True


def emit_data_note_once(window: BTC5MMarketWindow, state: LiveWatchState) -> bool:
    if not has_gamma_duration_inconsistency(window):
        return False
    if DATA_NOTE_GAMMA_DURATION in state.emitted_data_notes:
        return False
    print(DATA_NOTE_GAMMA_DURATION)
    state.emitted_data_notes.add(DATA_NOTE_GAMMA_DURATION)
    return True


def has_gamma_duration_inconsistency(window: BTC5MMarketWindow) -> bool:
    return any(has_gamma_duration_warning_text(warning) for warning in window.warnings)


def has_gamma_duration_warning_text(warning: str) -> bool:
    text = str(warning).lower()
    return "window duration" in text or "slug-implied 300s window" in text or "parsed gamma duration" in text


def maybe_print_warning_summary(cfg: LiveWatchConfig, state: LiveWatchState, *, now_monotonic: float | None = None) -> bool:
    if not cfg.show_warnings or not state.warning_counts:
        return False
    now = time.monotonic() if now_monotonic is None else now_monotonic
    interval = cfg.warnings_summary_every_seconds
    if state.last_warning_summary_monotonic is not None and interval > 0 and now - state.last_warning_summary_monotonic < interval:
        return False
    print(format_warning_counts(state.warning_counts, verbose=True))
    state.last_warning_summary_monotonic = now
    return True


def ensure_dashboard_html(cfg: LiveWatchConfig) -> Path | None:
    if not cfg.should_write_live_state or cfg.output_dir is None:
        return None
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.output_dir / DASHBOARD_JSON_FILENAME
    atomic_write_text(path, dashboard_html())
    return path


def maybe_write_live_state(
    cfg: LiveWatchConfig,
    window: BTC5MMarketWindow,
    snapshot: MarketSnapshot,
    k_diag: Any,
    rtds: RTDSCollector | None,
    state: LiveWatchState,
) -> bool:
    if cfg.output_dir is None or not (cfg.should_write_live_state or cfg.should_write_local_html):
        return False
    data = build_live_state(cfg, window, snapshot, k_diag, rtds, state)
    wrote = False
    if cfg.should_write_live_state:
        atomic_write_json(cfg.output_dir / "live_state.json", data)
        dashboard_path = cfg.output_dir / DASHBOARD_JSON_FILENAME
        if not dashboard_path.exists():
            atomic_write_text(dashboard_path, dashboard_html())
        wrote = True
    if cfg.should_write_local_html:
        write_local_dashboard_html(cfg, data)
        wrote = True
    return wrote


def data_quality_status(snapshot: MarketSnapshot, warning_count: int, k_status: str | None) -> str:
    if k_status not in {None, "valid_k", "pending_next_window"}:
        return "WARNING"
    if warning_count > 0 or snapshot.warnings:
        return "WARNING"
    if snapshot.up.best_bid is None or snapshot.down.best_bid is None:
        return "BAD"
    if snapshot.synthetic_mid_sum is not None and not (0.85 <= float(snapshot.synthetic_mid_sum) <= 1.15):
        return "WARNING"
    return "OK"


def paper_row_final_sim_pnl(row: PaperExitTradeRow) -> float | None:
    if row.fill_status != "filled":
        return None
    if row.closed:
        return row.realized_sim_pnl
    return row.live_mark_to_market_pnl


def paper_row_final_sim_return_pct(row: PaperExitTradeRow) -> float | None:
    if row.fill_status != "filled":
        return None
    if row.closed:
        return row.realized_return_pct
    return row.live_mark_to_market_return_pct


def signal_status_for_paper_row(row: PaperExitTradeRow | None) -> str:
    if row is None:
        return "NO_SIGNAL"
    if row.fill_status != "filled":
        return "SIGNAL_REJECTED"
    if row.exit_status == "open":
        return "OPEN_POSITION"
    if row.normalization_hit:
        return "NORMALIZED"
    if row.exit_status == NO_NORMALIZATION_STATUS:
        return "NO_EXIT"
    return "SIGNAL_FILLED"


def latest_selected_paper_row(
    rows: Iterable[PaperExitTradeRow],
    *,
    market_slug: str,
    strategy_id: str,
    exit_policy: str,
) -> PaperExitTradeRow | None:
    matches = [
        row
        for row in rows
        if row.market_slug == market_slug and row.signal_type == strategy_id and row.exit_policy == exit_policy
    ]
    return max(matches, key=lambda row: row.entry_ts_ms, default=None)


def build_live_simulation_state(cfg: LiveWatchConfig, window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState) -> dict[str, Any]:
    row = latest_selected_paper_row(
        state.paper_exit_rows,
        market_slug=window.market_slug,
        strategy_id=cfg.active_paper_strategy,
        exit_policy=cfg.active_paper_exit_policy,
    )
    status = signal_status_for_paper_row(row)
    favored_side, favored_book, underdog_side, underdog_book = favored_underdog(snapshot)
    target = None
    if row is not None:
        target = row.dynamic_target_bid
        if target is None:
            try:
                spec = exit_policy_spec(row.exit_policy)
                if spec.delta is not None and row.entry_ask is not None:
                    target = row.entry_ask + spec.delta
                elif spec.target_bid is not None:
                    target = spec.target_bid
            except ValueError:
                target = None
    current_bid = row.current_bid if row is not None else getattr(underdog_book, "best_bid", None)
    entry_ask = row.entry_ask if row is not None else getattr(underdog_book, "best_ask", None)
    top_ask_size = row.top_ask_size_at_entry if row is not None else getattr(underdog_book, "top_ask_size", None)
    fillable_notional = row.fillable_notional_at_top if row is not None else (
        entry_ask * top_ask_size if entry_ask is not None and top_ask_size is not None else None
    )
    age_seconds = None
    if row is not None:
        age_seconds = max(0.0, (snapshot.ts_ms - row.entry_ts_ms) / 1000.0)
    return {
        "mode": "Live Simulation Mode",
        "strategy": cfg.active_paper_strategy,
        "exit_policy": cfg.active_paper_exit_policy,
        "capital": cfg.paper_capital_per_signal,
        "status": status,
        "has_signal": row is not None,
        "has_open_position": bool(row is not None and row.fill_status == "filled" and row.exit_status == "open"),
        "rejection_reason": row.no_exit_reason if row is not None and row.fill_status != "filled" else None,
        "signal_ts_ms": row.signal_ts_ms if row is not None else None,
        "signal_utc": fmt_utc_ms(row.signal_ts_ms if row is not None else None),
        "favored_side": row.favored_outcome if row is not None else favored_side,
        "favored_mid": getattr(favored_book, "mid", None),
        "underdog_side": row.underdog_outcome if row is not None else underdog_side,
        "underdog_ask": entry_ask,
        "underdog_bid": current_bid,
        "top_ask_size": top_ask_size,
        "fillable_notional": fillable_notional,
        "fill_status": row.fill_status if row is not None else None,
        "side_bought": row.underdog_outcome if row is not None and row.fill_status == "filled" else None,
        "entry_ask": row.entry_ask if row is not None and row.fill_status == "filled" else None,
        "current_bid": current_bid if row is not None and row.fill_status == "filled" else None,
        "target_bid": target,
        "target_label": row.dynamic_target_label if row is not None else None,
        "contracts": row.contracts if row is not None and row.fill_status == "filled" else None,
        "final_sim_pnl": paper_row_final_sim_pnl(row) if row is not None else None,
        "final_sim_return_pct": paper_row_final_sim_return_pct(row) if row is not None else None,
        "age_seconds": age_seconds,
        "exit_status": row.exit_status if row is not None else None,
        "normalization_hit": row.normalization_hit if row is not None else False,
        "note": "Paper-only: entry uses underdog ASK; exit/current mark uses underdog BID; no orders are placed.",
    }


def build_strategy_summary_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        if not row.get("total_trades") and not row.get("filled_positions"):
            continue
        out.append(
            {
                "Strategy": row.get("display_name") or row.get("strategy_id"),
                "Exit Policy": row.get("exit_policy_display") or row.get("exit_policy"),
                "Positions": row.get("filled_positions"),
                "Rejected": row.get("rejected_attempts"),
                "Rejection Rate": row.get("rejection_rate"),
                "Hit Rate": row.get("hit_rate"),
                "Sim Win Rate": row.get("sim_win_rate"),
                "Total Sim PnL": row.get("total_final_sim_pnl"),
                "Avg PnL / Trade": row.get("avg_final_sim_pnl"),
                "Median PnL / Trade": row.get("median_final_sim_pnl"),
                "Best Trade": row.get("best_final_sim_pnl"),
                "Worst Trade": row.get("worst_final_sim_pnl"),
                "Avg Seconds to Normalize": row.get("avg_seconds_to_normalize"),
            }
        )
    return out


def build_live_state(
    cfg: LiveWatchConfig,
    window: BTC5MMarketWindow,
    snapshot: MarketSnapshot,
    k_diag: Any,
    rtds: RTDSCollector | None,
    state: LiveWatchState,
) -> dict[str, Any]:
    favored_side, favored_book, underdog_side, underdog_book = favored_underdog(snapshot)
    seconds_from_start = (snapshot.ts_ms / 1000.0 - float(window.start_ts)) if window.start_ts is not None else None
    time_remaining = (float(window.end_ts) - snapshot.ts_ms / 1000.0) if window.end_ts is not None else None
    paper_exit_summary = summarize_paper_exit_rows(
        state.paper_exit_rows,
        strategy_ids=cfg.paper_strategies,
        exit_policies=cfg.paper_exit_policies,
        current_ts_ms=snapshot.ts_ms,
    )
    paper_strategy_exit_summary = summarize_paper_exit_strategies(
        state.paper_exit_rows,
        strategy_ids=cfg.paper_strategies,
        exit_policies=cfg.paper_exit_policies,
        current_ts_ms=snapshot.ts_ms,
    )
    active_simulation = build_live_simulation_state(cfg, window, snapshot, state)
    k_status = getattr(k_diag, "k_status", snapshot.price_to_beat_status)
    warning_count = sum(state.warning_counts.values())
    return {
        "run_started_at_utc": fmt_utc_ms(state.started_at_ms),
        "updated_at_utc": fmt_utc_ms(snapshot.ts_ms),
        "research_only": True,
        "terminal_mode": cfg.terminal_mode,
        "dashboard_modes": {
            "live_simulation": {
                "active_strategy": cfg.active_paper_strategy,
                "active_exit_policy": cfg.active_paper_exit_policy,
                "description": "Live Simulation Mode displays one selected paper strategy and one selected exit policy.",
            },
            "research": {
                "description": "Research Mode compares alternative signal and exit-policy combinations as counterfactual simulations, not simultaneous real trades.",
            },
        },
        "persistence": dict(state.persistence or default_persistence_status(cfg, now_ms=snapshot.ts_ms)),
        "window": {
            "event_slug": window.event_slug,
            "market_slug": window.market_slug,
            "condition_id": window.condition_id,
            "start_ts": window.start_ts,
            "end_ts": window.end_ts,
            "start_utc": fmt_utc_ts(window.start_ts),
            "end_utc": fmt_utc_ts(window.end_ts),
            "seconds_from_start": round(seconds_from_start) if seconds_from_start is not None else None,
            "time_remaining_seconds": round(time_remaining) if time_remaining is not None else None,
            "k_status": k_status,
            "k_price": getattr(k_diag, "price_to_beat", snapshot.price_to_beat),
            "k_source_ts_ms": getattr(k_diag, "k_source_ts_ms", None),
        },
        "polymarket": {
            "up": book_live_state(snapshot.up),
            "down": book_live_state(snapshot.down),
            "synthetic_mid_sum": snapshot.synthetic_mid_sum,
            "synthetic_spread_sum": snapshot.synthetic_spread_sum,
        },
        "state": {
            "favored_outcome": favored_side,
            "favored_mid": getattr(favored_book, "mid", None),
            "underdog_outcome": underdog_side,
            "underdog_bid": getattr(underdog_book, "best_bid", None),
            "underdog_ask": getattr(underdog_book, "best_ask", None),
            "chainlink_btc": snapshot.chainlink_btc,
            "binance_btc": snapshot.binance_btc,
            "btc_distance_bps": snapshot.btc_distance_bps,
            "chainlink_ticks_parsed": rtds.stats.chainlink_ticks_parsed if rtds is not None else 0,
            "chainlink_ticks_received": rtds.stats.chainlink_ticks_received if rtds is not None else 0,
            "chainlink_parse_errors": rtds.stats.chainlink_parse_errors if rtds is not None else 0,
        },
        "chart": build_price_chart_state(window, snapshot, state),
        "thresholds": {
            "near_thresholds": list(cfg.near_thresholds),
            "favored_mid_threshold": cfg.favored_mid_threshold,
            "underdog_ask_max": cfg.underdog_ask_max,
            "max_seconds_from_start": cfg.max_seconds_from_start,
            "min_time_remaining": cfg.min_time_remaining,
            "max_favored_mid_first_60s": max_favored_mid_first_60s(window, state),
            "zero_signal_reason": zero_signal_reasons(cfg, window, snapshot, state)[0],
        },
        "official_signal_gate": build_signal_gate_status(cfg, window, snapshot, state),
        "current_alert": state.signals[-1].to_dict() if state.signals else None,
        "signals": [signal.to_dict() for signal in state.signals[-10:]],
        "active_markouts": [markout.to_dict() for markout in state.markouts[-10:]],
        "live_market_status": {
            "btc_price": snapshot.chainlink_btc,
            "price_to_beat": getattr(k_diag, "price_to_beat", snapshot.price_to_beat),
            "window_start_utc": fmt_utc_ts(window.start_ts),
            "window_end_utc": fmt_utc_ts(window.end_ts),
            "time_left_seconds": round(time_remaining) if time_remaining is not None else None,
            "market_slug": window.market_slug,
            "event_slug": window.event_slug,
            "data_quality_status": data_quality_status(snapshot, warning_count, k_status),
            "warning_count": warning_count,
        },
        "current_signal": active_simulation,
        "active_paper_position": active_simulation if active_simulation.get("has_open_position") else None,
        "forward_paper_markout": {
            "summary": summarize_paper_rows(state.paper_rows),
            "rows": [row.to_dict() for row in state.paper_rows[-10:]],
            "note": f"Simulated paper markout: entry underdog ASK to future underdog BID; Fixed ${cfg.paper_capital_per_signal:g}/signal; no real execution.",
            "capital_per_signal": cfg.paper_capital_per_signal,
            "fill_mode": cfg.paper_fill_mode,
        },
        "paper_strategies": summarize_paper_strategies(state.paper_rows, strategy_ids=cfg.paper_strategies, current_ts_ms=snapshot.ts_ms),
        "paper_exit_summary": paper_exit_summary,
        "paper_strategy_exit_summary": paper_strategy_exit_summary,
        "strategy_summary": build_strategy_summary_rows(paper_strategy_exit_summary),
        "paper_exit_trades": [row.to_dict() for row in state.paper_exit_rows[-20:]],
        "data_quality": {
            "k_capture": {
                "status": getattr(k_diag, "k_status", snapshot.price_to_beat_status),
                "valid_k": getattr(k_diag, "valid_k", None),
                "price_to_beat": getattr(k_diag, "price_to_beat", snapshot.price_to_beat),
                "k_source_ts_ms": getattr(k_diag, "k_source_ts_ms", None),
                "k_source_utc": fmt_utc_ms(getattr(k_diag, "k_source_ts_ms", None)),
            },
            "chainlink_ticks_received": rtds.stats.chainlink_ticks_received if rtds is not None else 0,
            "chainlink_ticks_parsed": rtds.stats.chainlink_ticks_parsed if rtds is not None else 0,
            "chainlink_parse_errors": rtds.stats.chainlink_parse_errors if rtds is not None else 0,
            "status": data_quality_status(snapshot, warning_count, k_status),
            "warnings_count": warning_count,
            "warning_counts": dict(state.warning_counts),
            "display_warning_counts": dict(display_warning_counter(state.warning_counts)),
            "warning_summary_compact": compact_warning_summary(state.warning_counts),
            "data_notes": [DATA_NOTE_GAMMA_DURATION] if any(has_gamma_duration_inconsistency(w) for w in state.windows) else [],
            "gamma_duration_note": DATA_NOTE_GAMMA_DURATION if any(has_gamma_duration_inconsistency(w) for w in state.windows) else None,
            "snapshot_warnings": list(snapshot.warnings),
            "raw_python_logs_suppressed": not cfg.show_raw_logs,
        },
    }



def build_price_chart_state(window: BTC5MMarketWindow, snapshot: MarketSnapshot, state: LiveWatchState, *, limit: int = 300) -> dict[str, Any]:
    """Return a compact in-memory BTC/K history for the local dashboard chart.

    This is dashboard-only derived state: it reuses observed snapshots, keeps the
    payload bounded, and intentionally does not affect strategy, signal, or paper
    math.
    """
    seen_ts: set[int] = set()
    source_snapshots = [snap for snap in state.snapshots if snap.market_slug == window.market_slug]
    if snapshot.market_slug == window.market_slug:
        source_snapshots.append(snapshot)
    points: list[dict[str, Any]] = []
    for snap in source_snapshots:
        if snap.ts_ms in seen_ts:
            continue
        seen_ts.add(snap.ts_ms)
        seconds_from_start = (snap.ts_ms / 1000.0 - float(window.start_ts)) if window.start_ts is not None else None
        points.append(
            {
                "ts_ms": snap.ts_ms,
                "t_seconds": round(seconds_from_start, 3) if seconds_from_start is not None else None,
                "chainlink_btc": snap.chainlink_btc,
                "binance_btc": snap.binance_btc,
                "price_to_beat": snap.price_to_beat,
                "btc_distance_bps": snap.btc_distance_bps,
            }
        )
    points = points[-max(1, int(limit)) :]
    markers = build_price_chart_strategy_markers(window, points, state)
    latest_k = snapshot.price_to_beat
    has_valid_k = latest_k is not None and snapshot.price_to_beat_status == "valid_k"
    return {
        "title": "BTC vs Price to Beat",
        "subtitle": "Chainlink BTC vs captured 5m open K; paper strategy entries shown as markers",
        "points": points,
        "strategy_markers": markers,
        "max_points": max(1, int(limit)),
        "price_to_beat": latest_k,
        "price_to_beat_status": snapshot.price_to_beat_status,
        "price_to_beat_valid": has_valid_k,
        "current_distance_bps": snapshot.btc_distance_bps,
        "empty_message": "Waiting for BTC price history…",
        "missing_k_message": "K not captured for this window",
    }


def build_price_chart_strategy_markers(
    window: BTC5MMarketWindow,
    points: list[dict[str, Any]],
    state: LiveWatchState,
) -> list[dict[str, Any]]:
    """Return one chart marker per simulated paper strategy entry.

    Each paper signal opens multiple exit-policy simulations. The chart should
    show the strategy entry once, not one dot per exit policy, otherwise the
    plot gets noisy and misleads the eye. Markers are paper-only diagnostics:
    no wallet/auth/orders are involved.
    """
    markers: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    by_key: dict[tuple[str, str, int], dict[str, Any]] = {}
    for row in state.paper_exit_rows:
        if row.market_slug != window.market_slug:
            continue
        key = (row.parent_signal_id, row.signal_type, int(row.entry_ts_ms))
        item = by_key.setdefault(
            key,
            {
                "row": row,
                "exit_policy_count": 0,
                "open_policy_count": 0,
                "normalized_policy_count": 0,
                "no_exit_policy_count": 0,
            },
        )
        item["exit_policy_count"] += 1
        if row.normalization_hit:
            item["normalized_policy_count"] += 1
        elif row.exit_status == "open":
            item["open_policy_count"] += 1
        elif row.exit_status == NO_NORMALIZATION_STATUS:
            item["no_exit_policy_count"] += 1

    for key, item in sorted(by_key.items(), key=lambda kv: (kv[0][2], kv[0][1])):
        if key in seen:
            continue
        seen.add(key)
        row: PaperExitTradeRow = item["row"]
        seconds_from_start = (row.entry_ts_ms / 1000.0 - float(window.start_ts)) if window.start_ts is not None else None
        btc_at_entry = nearest_chart_btc(points, row.entry_ts_ms)
        if btc_at_entry is None and row.k_price is not None and row.btc_distance_bps is not None:
            btc_at_entry = float(row.k_price) * math.exp(float(row.btc_distance_bps) / 10_000.0)
        markers.append(
            {
                "ts_ms": row.entry_ts_ms,
                "t_seconds": round(seconds_from_start, 3) if seconds_from_start is not None else None,
                "btc": round(float(btc_at_entry), 8) if btc_at_entry is not None else None,
                "signal_type": row.signal_type,
                "source_type": row.source_type,
                "strategy": row.signal_type,
                "label": row.signal_type,
                "side": row.underdog_outcome,
                "entry_ask": row.entry_ask,
                "parent_signal_id": row.parent_signal_id,
                "exit_policy_count": item["exit_policy_count"],
                "open_policy_count": item["open_policy_count"],
                "normalized_policy_count": item["normalized_policy_count"],
                "no_exit_policy_count": item["no_exit_policy_count"],
                "paper_only": True,
            }
        )
    return markers


def nearest_chart_btc(points: list[dict[str, Any]], ts_ms: int) -> float | None:
    candidates = [
        point
        for point in points
        if point.get("ts_ms") is not None and point.get("chainlink_btc") is not None
    ]
    if not candidates:
        return None
    nearest = min(candidates, key=lambda point: abs(int(point["ts_ms"]) - int(ts_ms)))
    try:
        return float(nearest["chainlink_btc"])
    except (TypeError, ValueError):
        return None


def book_live_state(book: Any) -> dict[str, Any]:
    return {
        "best_bid": getattr(book, "best_bid", None),
        "best_ask": getattr(book, "best_ask", None),
        "mid": getattr(book, "mid", None),
        "spread": getattr(book, "spread", None),
        "top_bid_size": getattr(book, "top_bid_size", None),
        "top_ask_size": getattr(book, "top_ask_size", None),
    }


def display_warning_counter(counter: Counter[str]) -> Counter[str]:
    display: Counter[str] = Counter()
    for key, value in counter.items():
        display[display_warning_key(key)] += value
    return display


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, default=str), encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_local_dashboard_html(cfg: LiveWatchConfig, data: dict[str, Any]) -> Path:
    if cfg.output_dir is None:
        raise ValueError("output_dir is required to write dashboard_local_live.html")
    path = cfg.output_dir / DASHBOARD_LOCAL_LIVE_FILENAME
    atomic_write_text(path, build_local_dashboard_html(data, refresh_seconds=cfg.local_html_refresh_seconds))
    return path


def maybe_write_final_report(
    cfg: LiveWatchConfig,
    summary: dict[str, Any],
    state: LiveWatchState,
    k_diagnostics: list[Any],
    early_window_extremes: list[Any],
    near_misses: list[Any],
    rtds: RTDSCollector,
    *,
    run_ended_ms: int,
) -> Path | None:
    if not cfg.should_write_final_report or cfg.output_dir is None:
        return None
    path = cfg.output_dir / "report_local.html"
    html_text = build_final_report_html(
        summary=summary,
        state=state,
        k_diagnostics=k_diagnostics,
        early_window_extremes=early_window_extremes,
        near_misses=near_misses,
        rtds=rtds,
        run_ended_ms=run_ended_ms,
    )
    atomic_write_text(path, html_text)
    return path


def build_local_dashboard_html(data: dict[str, Any], *, refresh_seconds: float = 2.0) -> str:
    refresh_seconds = max(0.2, float(refresh_seconds))
    refresh_ms = int(round(refresh_seconds * 1000))
    refresh_label = fmt_interval_seconds(refresh_seconds)
    window = data.get("window") or {}
    state = data.get("state") or {}
    polymarket = data.get("polymarket") or {}
    thresholds = data.get("thresholds") or {}
    quality = data.get("data_quality") or {}
    live_market = data.get("live_market_status") or {}
    current_signal = data.get("current_signal") or {}
    active_position = data.get("active_paper_position") or {}
    modes = data.get("dashboard_modes") or {}
    persistence = data.get("persistence") or {}
    paper = data.get("forward_paper_markout") or {}
    paper_strategies = data.get("paper_strategies") or []
    paper_overall = (paper.get("summary") or {}).get("overall") or {}
    paper_exit_summary = data.get("paper_exit_summary") or {}
    paper_exit_overall = (paper_exit_summary.get("overall") or {})
    paper_strategy_exit_summary = data.get("paper_strategy_exit_summary") or []
    paper_exit_position_rows = [
        dict(pos, strategy_id=row.get("strategy_id"), display_name=row.get("display_name"), exit_policy=row.get("exit_policy"))
        for row in paper_strategy_exit_summary
        for pos in (row.get("current_positions") or [])
    ]
    warning_counts = quality.get("display_warning_counts") or {}
    data_notes = quality.get("data_notes") or []
    k_capture = quality.get("k_capture") or {}
    embedded_json = json.dumps(data, indent=2, sort_keys=True, default=str).replace("</", "<\\/")

    elapsed = parse_optional_float(window.get("seconds_from_start"))
    remaining = parse_optional_float(window.get("time_remaining_seconds"))
    duration = max(1.0, elapsed + remaining) if elapsed is not None and remaining is not None else None
    progress_pct = min(100.0, max(0.0, ((elapsed or 0.0) / duration * 100.0))) if duration else None
    k_status = window.get("k_status") or k_capture.get("status") or "unknown"
    feed_status = "OK" if not any("feed_" in str(key) for key in warning_counts.keys()) else "check"
    total_final_pnl = paper_exit_overall.get("total_final_sim_pnl", paper_exit_overall.get("total_realized_sim_pnl", paper_overall.get("total_final_paper_pnl")))
    official_signals = len(data.get("signals") or [])
    max_mid = thresholds.get("max_favored_mid_first_60s")
    favored_mid = state.get("favored_mid")
    chart = data.get("chart") or {}
    chart_points = chart.get("points") or []
    chart_has_k = bool(chart.get("price_to_beat_valid"))
    chart_distance_bps = chart.get("current_distance_bps")
    chart_distance_class = "pos" if parse_optional_float(chart_distance_bps) is not None and float(chart_distance_bps) >= 0 else "neg"
    chart_status_text = chart.get("missing_k_message") if not chart_has_k else f"Distance {fmt_float(chart_distance_bps, 2)} bps"

    signal_status = current_signal.get("status") or "NO_SIGNAL"
    signal_pill_class = "ok" if signal_status in {"OPEN_POSITION", "NORMALIZED", "SIGNAL_FILLED"} else "warn" if signal_status in {"SIGNAL_REJECTED", "NO_EXIT"} else ""
    signal_rows = [
        ("Strategy", current_signal.get("strategy")),
        ("Exit policy", current_signal.get("exit_policy")),
        ("Favored side", current_signal.get("favored_side")),
        ("Favored mid", fmt_price_cell(current_signal.get("favored_mid"))),
        ("Underdog side", current_signal.get("underdog_side")),
        ("Underdog ask", fmt_price_cell(current_signal.get("underdog_ask"))),
        ("Underdog bid", fmt_price_cell(current_signal.get("underdog_bid"))),
        ("Top ask size", fmt_float(current_signal.get("top_ask_size"), 2)),
        ("Fillable notional", fmt_money(current_signal.get("fillable_notional"))),
        ("Status", signal_status),
        ("Rejection reason", current_signal.get("rejection_reason") or "n/a"),
    ]
    active_position_rows = [
        ("Active strategy", active_position.get("strategy")),
        ("Active exit policy", active_position.get("exit_policy")),
        ("Side bought", active_position.get("side_bought")),
        ("Paper entry ask", fmt_price_cell(active_position.get("entry_ask"))),
        ("Current bid", fmt_price_cell(active_position.get("current_bid"))),
        ("Normalization target", fmt_price_cell(active_position.get("target_bid"))),
        ("Contracts", fmt_float(active_position.get("contracts"), 2)),
        ("Mark-to-Bid PnL", fmt_money(active_position.get("final_sim_pnl"))),
        ("Return", fmt_pct_points(active_position.get("final_sim_return_pct"))),
        ("Age", fmt_whole_seconds(active_position.get("age_seconds"))),
        ("Status", active_position.get("status") or active_position.get("exit_status")),
    ] if active_position else []
    persistence_rows = [
        ("Persistent Local State", "ON" if persistence.get("enabled") else "OFF"),
        ("Saved signals", persistence.get("saved_signals", 0)),
        ("Saved positions", persistence.get("saved_positions", 0)),
        ("Open resumed positions", persistence.get("open_resumed_positions", 0)),
        ("Last saved", persistence.get("last_saved_at") or "n/a"),
        ("Monitoring gap", "Yes" if persistence.get("monitoring_gap") else "No"),
    ]
    strategy_summary_rows = [
        {
            "Strategy": row.get("Strategy"),
            "Exit Policy": row.get("Exit Policy"),
            "Positions": row.get("Positions"),
            "Rejected": row.get("Rejected"),
            "Rejection Rate": fmt_percent_cell(row.get("Rejection Rate")),
            "Hit Rate": fmt_percent_cell(row.get("Hit Rate")),
            "Sim Win Rate": fmt_percent_cell(row.get("Sim Win Rate")),
            "Total Sim PnL": (pnl_class(row.get("Total Sim PnL")), fmt_money(row.get("Total Sim PnL"))),
            "Avg PnL / Trade": (pnl_class(row.get("Avg PnL / Trade")), fmt_money(row.get("Avg PnL / Trade"))),
            "Median PnL / Trade": (pnl_class(row.get("Median PnL / Trade")), fmt_money(row.get("Median PnL / Trade"))),
            "Best Trade": (pnl_class(row.get("Best Trade")), fmt_money(row.get("Best Trade"))),
            "Worst Trade": (pnl_class(row.get("Worst Trade")), fmt_money(row.get("Worst Trade"))),
            "Avg Seconds to Normalize": fmt_whole_seconds(row.get("Avg Seconds to Normalize")),
        }
        for row in (data.get("strategy_summary") or [])
    ]
    exit_strategy_rows = [
        {
            "Strategy": row.get("display_name") or row.get("strategy_id"),
            "Exit Policy": row.get("exit_policy_display") or row.get("exit_policy"),
            "Positions": row.get("filled_positions", row.get("filled_trades")),
            "Open": row.get("open_positions", row.get("open_trades")),
            "Normalized": row.get("normalized_positions", row.get("normalized_trades")),
            "No Exit": row.get("no_exit_positions", row.get("no_exit_trades")),
            "Rejected": row.get("rejected_attempts"),
            "Hit Rate": fmt_percent_cell(row.get("hit_rate")),
            "Sim WR": fmt_percent_cell(row.get("sim_win_rate")),
            "Final Sim PnL": (pnl_class(row.get("total_final_sim_pnl")), fmt_money(row.get("total_final_sim_pnl"))),
            "Current Target": row.get("current_target") or row.get("current_target_label"),
        }
        for row in paper_strategy_exit_summary
    ]
    exit_position_rows = [
        {
            "Strategy": row.get("display_name") or row.get("strategy_id"),
            "Exit Policy": row.get("exit_policy_display") or row.get("exit_policy"),
            "Current Target": row.get("current_target_bid") if row.get("current_target_bid") is not None else row.get("current_target_label"),
            "Side": row.get("side"),
            "Entry Ask": fmt_price_cell(row.get("entry_ask")),
            "Current Bid": fmt_price_cell(row.get("current_bid")),
            "Contracts": fmt_float(row.get("contracts"), 2),
            "Final Sim PnL": (pnl_class(row.get("final_sim_pnl")), fmt_money(row.get("final_sim_pnl"))),
            "Return %": (pnl_class(row.get("final_sim_return_pct")), fmt_pct_points(row.get("final_sim_return_pct"))),
            "Status": row.get("exit_status"),
            "Age": fmt_whole_seconds(row.get("age_seconds")),
        }
        for row in paper_exit_position_rows
    ]
    book_rows = [
        {"Side": "Up", "Bid": fmt_price_cell((polymarket.get("up") or {}).get("best_bid")), "Ask": fmt_price_cell((polymarket.get("up") or {}).get("best_ask")), "Mid": fmt_price_cell((polymarket.get("up") or {}).get("mid")), "Spread": fmt_price_cell((polymarket.get("up") or {}).get("spread")), "AskSize": fmt_float((polymarket.get("up") or {}).get("top_ask_size"), 2)},
        {"Side": "Down", "Bid": fmt_price_cell((polymarket.get("down") or {}).get("best_bid")), "Ask": fmt_price_cell((polymarket.get("down") or {}).get("best_ask")), "Mid": fmt_price_cell((polymarket.get("down") or {}).get("mid")), "Spread": fmt_price_cell((polymarket.get("down") or {}).get("spread")), "AskSize": fmt_float((polymarket.get("down") or {}).get("top_ask_size"), 2)},
    ]
    threshold_chips = "".join(
        f'<span class="chip {"hit" if is_number_at_least(max_mid, threshold) else ""}">crossed {h(int(float(threshold) * 100))}</span>'
        for threshold in (thresholds.get("near_thresholds") or [])
    ) or '<span class="muted">No thresholds configured.</span>'
    current_positions_section = ""
    exit_current_positions_section = ""
    if exit_position_rows:
        exit_current_positions_section = (
            '<section class="panel wide">'
            '<div class="section-head"><div><h2>Open simulated positions</h2><p>Only filled $100 paper positions · entry ASK → current BID mark · no real execution</p></div></div>'
            + html_table_rich(exit_position_rows, headers=["Strategy", "Exit Policy", "Current Target", "Side", "Entry Ask", "Current Bid", "Contracts", "Final Sim PnL", "Return %", "Status", "Age"], empty_message="No open explicit-exit paper positions.")
            + '</section>'
        )
    warning_top_rows = [{"Warning": key, "Count": value} for key, value in sorted(warning_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    data_note_text = "; ".join(str(note) for note in data_notes[:2]) if data_notes else "none"
    progress_width = f"{progress_pct:.1f}%" if progress_pct is not None else "0%"

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>BTC 5m Monitor · Local Live</title>
  <style>
    :root {{ color-scheme: light dark; --bg:#f6f8fb; --ink:#101828; --muted:#667085; --panel:#ffffff; --panel2:#f9fafb; --line:#e4e7ec; --brand:#155eef; --good:#067647; --good-bg:#ecfdf3; --bad:#b42318; --warn:#b54708; --warn-bg:#fffaeb; --shadow:0 16px 40px rgba(16,24,40,.08); }}
    @media (prefers-color-scheme: dark) {{ :root {{ --bg:#0b1220; --ink:#eef4ff; --muted:#98a2b3; --panel:#111827; --panel2:#162033; --line:#263244; --brand:#84caff; --good:#75e0a7; --good-bg:#073b2a; --bad:#f97066; --warn:#fdb022; --warn-bg:#3b2b0b; --shadow:0 18px 44px rgba(0,0,0,.28); }} }}
    * {{ box-sizing:border-box; }} body {{ margin:0; background:linear-gradient(180deg,var(--bg),var(--panel2)); color:var(--ink); font-family:Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; font-size:14px; }}
    .shell {{ width:min(1440px, calc(100vw - 32px)); margin:0 auto; padding:18px 0 28px; }} header {{ display:flex; align-items:center; justify-content:space-between; gap:16px; padding:12px 0 16px; border-bottom:1px solid var(--line); margin-bottom:16px; }}
    h1 {{ margin:0; font-size:22px; letter-spacing:-.03em; }} h2 {{ margin:0; font-size:14px; letter-spacing:.01em; }} p {{ margin:4px 0 0; color:var(--muted); }} .topline {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; color:var(--muted); font-size:12px; }}
    .pill,.chip {{ display:inline-flex; align-items:center; gap:6px; border:1px solid var(--line); border-radius:999px; padding:5px 10px; background:var(--panel); font-weight:700; font-size:12px; }} .pill.ok {{ color:var(--good); background:var(--good-bg); border-color:transparent; }} .pill.warn {{ color:var(--warn); background:var(--warn-bg); border-color:transparent; }}
    .grid {{ display:grid; grid-template-columns:repeat(12,1fr); gap:12px; }} .kpi,.panel {{ background:var(--panel); border:1px solid var(--line); border-radius:18px; padding:14px; box-shadow:var(--shadow); overflow:hidden; }} .kpi {{ grid-column:span 12; min-height:104px; }} .panel {{ grid-column:span 12; padding:16px; }} @media (min-width:760px) {{ .kpi {{ grid-column:span 4; }} }} @media (min-width:980px) {{ .half {{ grid-column:span 6; }} }} @media (min-width:1120px) {{ .kpi {{ grid-column:span 2; }} .kpi.wide-kpi {{ grid-column:span 4; }} }}
    .label {{ color:var(--muted); font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:.05em; }} .value {{ margin-top:8px; font-size:24px; font-weight:800; letter-spacing:-.03em; }} .sub,.small,.muted,.empty {{ color:var(--muted); font-size:12px; }} .progress {{ height:8px; margin-top:12px; border-radius:999px; background:var(--line); overflow:hidden; }} .bar {{ height:100%; width:{h(progress_width)}; background:linear-gradient(90deg,var(--brand),#12b76a); }}
    .section-head {{ display:flex; align-items:flex-start; justify-content:space-between; gap:12px; margin-bottom:12px; }} table {{ width:100%; border-collapse:separate; border-spacing:0; font-variant-numeric:tabular-nums; }} th,td {{ padding:9px 10px; border-bottom:1px solid var(--line); text-align:left; white-space:nowrap; }} th {{ color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.05em; background:var(--panel2); }} tr:last-child td {{ border-bottom:0; }} td {{ font-size:13px; }} details {{ grid-column:span 12; }} summary {{ cursor:pointer; font-weight:800; }} .mode-note {{ border:1px solid var(--line); border-radius:16px; padding:12px; background:var(--panel2); color:var(--muted); line-height:1.45; }}
    .pos {{ color:var(--good); }} .neg {{ color:var(--bad); }} .neutral {{ color:var(--muted); }} .chips,.legend {{ display:flex; flex-wrap:wrap; gap:8px; }} .chip.hit {{ color:var(--good); background:var(--good-bg); border-color:transparent; }} .quality {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:10px; }} .quality-item {{ border:1px solid var(--line); border-radius:14px; padding:10px; background:var(--panel2); }}
    .chart-card {{ min-height:360px; }} .chart-top {{ display:flex; align-items:flex-start; justify-content:space-between; gap:18px; margin-bottom:10px; }} .distance {{ text-align:right; min-width:150px; }} .distance strong {{ display:block; font-size:28px; letter-spacing:-.04em; }} .legend {{ align-items:center; color:var(--muted); font-size:12px; font-weight:700; }} .dot {{ width:10px; height:10px; border-radius:999px; display:inline-block; }} .dot.btc {{ background:#0ea5e9; }} .dot.k {{ background:#f59e0b; }} .dot.exec {{ background:#a855f7; box-shadow:0 0 0 3px rgba(168,85,247,.16); }} .chart-wrap {{ position:relative; min-height:250px; border:1px solid var(--line); border-radius:16px; background:linear-gradient(180deg,var(--panel2),var(--panel)); overflow:hidden; }} #btc-price-chart {{ display:block; width:100%; height:250px; }} .chart-empty {{ position:absolute; inset:0; display:flex; align-items:center; justify-content:center; text-align:center; padding:20px; color:var(--muted); font-weight:700; }} .chart-meta {{ display:flex; justify-content:space-between; gap:12px; margin-top:8px; color:var(--muted); font-size:12px; }}
  </style>
</head>
<body>
  <div class="shell">
    <header><div><h1>BTC 5m Strategy Monitoring Cockpit</h1><div class="topline"><span>Research/Paper only · RESEARCH ONLY</span><span>·</span><span>Last updated {h(data.get('updated_at_utc'))}</span><span>·</span><span>Auto-refresh {h(refresh_label)}</span></div></div><span class="pill {'ok' if quality.get('status') == 'OK' else 'warn'}">Data Quality: {h(quality.get('status') or 'UNKNOWN')}</span></header>
    <section class="grid" aria-label="KPI cards">
      <div class="kpi wide-kpi"><div class="label">Live Market Status</div><div class="value">{h(fmt_float(live_market.get('btc_price'), 2))}</div><div class="sub">BTC Chainlink · K {h(fmt_float(live_market.get('price_to_beat'), 2))} · distance {h(fmt_float(state.get('btc_distance_bps'), 2))} bps</div></div>
      <div class="kpi wide-kpi"><div class="label">Current Window</div><div class="value">{h(fmt_whole_seconds(live_market.get('time_left_seconds')))}</div><div class="sub">{h(window.get('start_utc'))} → {h(window.get('end_utc'))}<br>{h(live_market.get('market_slug'))}</div><div class="progress"><div class="bar"></div></div></div>
      <div class="kpi"><div class="label">Data Quality</div><div class="value">{h(live_market.get('data_quality_status'))}</div><div class="sub">{h(live_market.get('warning_count', 0))} warnings · K {h(k_status)}</div></div>
      <div class="kpi"><div class="label">Current Signal</div><div class="value">{h(signal_status)}</div><div class="sub">{h(current_signal.get('strategy'))} · {h(current_signal.get('exit_policy'))}</div></div>
      <div class="kpi wide-kpi"><div class="label">Selected Strategy PnL</div><div class="value {pnl_class(current_signal.get('final_sim_pnl'))}">{h(fmt_money(current_signal.get('final_sim_pnl')))}</div><div class="sub">Mark-to-Bid PnL · fixed ${h(fmt_float(current_signal.get('capital') or 100, 2))} paper notional</div></div>
    </section>
    <main class="grid" style="margin-top:12px;">
      <section class="panel half"><div class="section-head"><div><h2>Current Signal</h2><p>Latest selected paper signal and fillability at the observed top ask.</p></div><span class="pill {signal_pill_class}">{h(signal_status)}</span></div>{kv_table(signal_rows)}<p class="small">Rejected signals are not included in PnL because the top ask did not contain enough size to simulate a $100 entry.</p></section>
      <section class="panel half"><div class="section-head"><div><h2>Active Paper Position</h2><p>Open Paper Position details for one selected strategy + one selected exit policy.</p></div><span class="pill">paper only</span></div>{kv_table(active_position_rows) if active_position_rows else '<p class="empty">No open paper position for the selected Live Simulation Mode.</p>'}<p class="small">PnL is calculated using bid prices because a long paper position would need to sell into the bid to exit.</p></section>
      <section class="panel half"><div class="section-head"><div><h2>Persistent Local State</h2><p>Local paper-simulation continuity across dashboard restarts.</p></div><span class="pill {'ok' if persistence.get('enabled') else 'warn'}">{h('ON' if persistence.get('enabled') else 'OFF')}</span></div>{kv_table(persistence_rows)}{f'<p class="small neg">{h(persistence.get("monitoring_gap_message"))}</p>' if persistence.get('monitoring_gap_message') else '<p class="small">State is stored locally only; no wallet, authentication, or orders are used.</p>'}</section>
      <section class="panel wide"><div class="section-head"><div><h2>Live Simulation Mode vs Research Mode</h2><p>Conceptual separation to avoid misleading PnL aggregation.</p></div></div><div class="mode-note"><strong>Live Simulation Mode</strong> displays one selected paper strategy: <strong>{h(current_signal.get('strategy'))}</strong> with exit policy <strong>{h(current_signal.get('exit_policy'))}</strong>.<br><strong>Research Mode</strong> compares alternative signal and exit-policy combinations. Multiple exit policies are counterfactual simulations, not simultaneous real trades.</div></section>
      <section class="panel wide chart-card" aria-labelledby="btc-price-chart-title"><div class="chart-top"><div><h2 id="btc-price-chart-title">BTC vs Price to Beat</h2><p>Chainlink BTC vs captured 5m open K · paper strategy entries marked as dots</p><div class="legend" aria-label="Chart legend"><span><span class="dot btc"></span> BTC</span><span><span class="dot k"></span> K</span><span><span class="dot exec"></span> Paper strategy entry</span></div></div><div class="distance"><div class="label">Current distance</div><strong class="{chart_distance_class}">{h(fmt_float(chart_distance_bps, 2))} bps</strong><p>{h(chart_status_text)}</p></div></div><div class="chart-wrap"><svg id="btc-price-chart" role="img" aria-label="BTC vs Price to Beat chart"></svg><div class="chart-empty" id="btc-price-chart-empty">{h(chart.get('empty_message') if len(chart_points) < 2 else chart_status_text)}</div></div><div class="chart-meta"><span>{h(len(chart_points))} points · {h(len(chart.get('strategy_markers') or []))} paper entries · max {h(chart.get('max_points', 300))}</span><span>{h(chart.get('price_to_beat_status') or 'unknown')}</span></div></section>
      <section class="panel wide"><div class="section-head"><div><h2>Strategy Summary — Strategy × Exit Policy</h2><p>Session performance by counterfactual strategy and exit policy. Positions are filled positions only; Final Sim PnL uses realized exits or the latest/current BID mark. These are not simultaneous trades.</p></div><span class="pill">Research Mode</span></div>{html_table_rich(strategy_summary_rows, headers=["Strategy", "Exit Policy", "Positions", "Rejected", "Rejection Rate", "Hit Rate", "Sim Win Rate", "Total Sim PnL", "Avg PnL / Trade", "Median PnL / Trade", "Best Trade", "Worst Trade", "Avg Seconds to Normalize"], empty_message="No paper strategy rows yet.")}<p class="small">Hit Rate measures how often the underdog bid touched the normalization target. Research Mode compares alternative exit policies; these are counterfactual simulations.</p></section>
      <details class="panel"><summary>Advanced Research Diagnostics</summary><div style="margin-top:14px;" class="grid"><section class="panel half"><div class="section-head"><div><h2>Polymarket book</h2><p>Top-of-book snapshot · synthetic mid sum {h(fmt_float(polymarket.get('synthetic_mid_sum'), 3))}</p></div></div>{html_table(book_rows, headers=["Side", "Bid", "Ask", "Mid", "Spread", "AskSize"], empty_message="No Polymarket book snapshot available.")}</section><section class="panel half"><div class="section-head"><div><h2>Thresholds</h2><p>Max favored first 60s: {h(fmt_float(max_mid, 3))} · current favored: {h(fmt_float(favored_mid, 3))}</p></div></div><div class="chips">{threshold_chips}</div><p class="small">Zero-signal reason: {h(thresholds.get('zero_signal_reason'))}</p></section><section class="panel wide"><div class="section-head"><div><h2>All Counterfactual Exit Policies</h2><p>Full matrix for research, not live-trade aggregation.</p></div></div>{html_table_rich(exit_strategy_rows, headers=["Strategy", "Exit Policy", "Positions", "Open", "Normalized", "No Exit", "Rejected", "Hit Rate", "Sim WR", "Final Sim PnL", "Current Target"], empty_message="No explicit exit-policy paper trades yet.")}</section><section class="panel wide"><div class="section-head"><div><h2>Data Quality Details</h2><p>Warnings, K capture, feed parsing, known Gamma notes.</p></div><span class="pill {'ok' if not quality.get('warnings_count') else 'warn'}">{h(quality.get('warnings_count', 0))} warnings</span></div><div class="quality"><div class="quality-item"><div class="label">K capture</div><strong>{h(k_capture.get('status'))}</strong><p>{h(k_capture.get('k_source_utc'))}</p></div><div class="quality-item"><div class="label">Chainlink parsed/errors</div><strong>{h(quality.get('chainlink_ticks_parsed', 0))} / {h(quality.get('chainlink_parse_errors', 0))}</strong><p>feed status {h(feed_status)}</p></div><div class="quality-item"><div class="label">Warnings count</div><strong>{h(quality.get('warnings_count', 0))}</strong><p>top few only</p></div><div class="quality-item"><div class="label">Gamma duration note</div><p>{h(quality.get('gamma_duration_note') or data_note_text)}</p></div></div>{html_table(warning_top_rows, headers=["Warning", "Count"], empty_message="No warnings counted.")}</section></div></details>
    </main>
  </div>
  <script type="application/json" id="live-state">{embedded_json}</script>
  <script>
    (function () {{
      const raw = document.getElementById('live-state');
      const svg = document.getElementById('btc-price-chart');
      const empty = document.getElementById('btc-price-chart-empty');
      if (!raw || !svg) return;
      const data = JSON.parse(raw.textContent || '{{}}');
      const chart = data.chart || {{}};
      const points = (chart.points || []).filter(function (point) {{ return Number.isFinite(Number(point.chainlink_btc)); }});
      const markers = (chart.strategy_markers || []).filter(function (marker) {{
        return Number.isFinite(Number(marker.t_seconds)) && Number.isFinite(Number(marker.btc));
      }});
      const hasK = Boolean(chart.price_to_beat_valid) && Number.isFinite(Number(chart.price_to_beat));
      if (points.length < 2 || !hasK) {{
        if (empty) empty.textContent = hasK ? (chart.empty_message || 'Waiting for BTC price history…') : (chart.missing_k_message || 'K not captured for this window');
        return;
      }}
      if (empty) empty.style.display = 'none';
      const width = 980, height = 250, pad = {{ left: 68, right: 22, top: 22, bottom: 34 }};
      svg.setAttribute('viewBox', `0 0 ${{width}} ${{height}}`);
      const times = points.map(function (point, index) {{ return Number.isFinite(Number(point.t_seconds)) ? Number(point.t_seconds) : index; }});
      const values = points.flatMap(function (point) {{
        const row = [Number(point.chainlink_btc), Number(chart.price_to_beat)];
        return row.filter(Number.isFinite);
      }}).concat(markers.map(function (marker) {{ return Number(marker.btc); }}).filter(Number.isFinite));
      let minY = Math.min.apply(null, values), maxY = Math.max.apply(null, values);
      const range = Math.max(1, maxY - minY);
      minY -= range * 0.08; maxY += range * 0.08;
      const minX = Math.min.apply(null, times), maxX = Math.max.apply(null, times);
      const spanX = Math.max(1, maxX - minX);
      const x = function (t) {{ return pad.left + ((t - minX) / spanX) * (width - pad.left - pad.right); }};
      const y = function (v) {{ return pad.top + ((maxY - v) / Math.max(1, maxY - minY)) * (height - pad.top - pad.bottom); }};
      const money = function (v) {{ return '$' + Number(v).toLocaleString(undefined, {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }}); }};
      const sec = function (v) {{ return '+' + Math.round(v) + 's'; }};
      const ns = svg.namespaceURI;
      const add = function (name, attrs, text) {{ const el = document.createElementNS(ns, name); Object.entries(attrs || {{}}).forEach(function (entry) {{ el.setAttribute(entry[0], entry[1]); }}); if (text !== undefined) el.textContent = text; svg.appendChild(el); return el; }};
      svg.textContent = '';
      for (let i = 0; i <= 3; i++) {{
        const value = minY + ((maxY - minY) * i / 3);
        const yy = y(value);
        add('line', {{ x1: pad.left, x2: width - pad.right, y1: yy, y2: yy, stroke: 'currentColor', 'stroke-opacity': '0.10' }});
        add('text', {{ x: 10, y: yy + 4, fill: 'currentColor', 'fill-opacity': '0.62', 'font-size': 11 }}, money(value));
      }}
      [minX, minX + spanX / 2, maxX].forEach(function (value) {{
        const xx = x(value);
        add('line', {{ x1: xx, x2: xx, y1: pad.top, y2: height - pad.bottom, stroke: 'currentColor', 'stroke-opacity': '0.06' }});
        add('text', {{ x: xx, y: height - 10, fill: 'currentColor', 'fill-opacity': '0.62', 'font-size': 11, 'text-anchor': 'middle' }}, sec(value));
      }});
      const pathFor = function (accessor) {{
        return points.map(function (point, index) {{ return [point, times[index]]; }})
          .filter(function (pair) {{ return Number.isFinite(Number(accessor(pair[0]))); }})
          .map(function (pair, index) {{ return (index ? 'L' : 'M') + x(pair[1]).toFixed(1) + ',' + y(Number(accessor(pair[0]))).toFixed(1); }})
          .join(' ');
      }};
      add('line', {{ x1: pad.left, x2: width - pad.right, y1: y(Number(chart.price_to_beat)), y2: y(Number(chart.price_to_beat)), stroke: '#f59e0b', 'stroke-width': 2, 'stroke-dasharray': '7 7' }});
      add('path', {{ d: pathFor(function (point) {{ return point.chainlink_btc; }}), fill: 'none', stroke: '#0ea5e9', 'stroke-width': 3.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }});
      markers.forEach(function (marker) {{
        const xx = x(Number(marker.t_seconds));
        const yy = y(Number(marker.btc));
        const entryAsk = Number.isFinite(Number(marker.entry_ask)) ? Number(marker.entry_ask).toFixed(3) : 'n/a';
        const title = `${{marker.label || marker.strategy || 'paper_entry'}} · ${{marker.side || 'underdog'}} ask ${{entryAsk}} · ${{marker.exit_policy_count || 0}} exit policies`;
        const circle = add('circle', {{ cx: xx, cy: yy, r: 5.8, fill: '#a855f7', stroke: 'white', 'stroke-width': 2, 'data-paper-entry': marker.label || marker.strategy || 'paper_entry' }});
        const titleNode = document.createElementNS(ns, 'title');
        titleNode.textContent = title;
        circle.appendChild(titleNode);
      }});
      const last = points[points.length - 1];
      add('circle', {{ cx: x(times[times.length - 1]), cy: y(Number(last.chainlink_btc)), r: 4.5, fill: '#0ea5e9', stroke: 'white', 'stroke-width': 2 }});
      add('text', {{ x: width - pad.right, y: y(Number(chart.price_to_beat)) - 8, fill: '#b45309', 'font-size': 12, 'text-anchor': 'end', 'font-weight': 700 }}, 'K ' + money(chart.price_to_beat));
    }})();
    setTimeout(function () {{ window.location.reload(); }}, {refresh_ms});
  </script>
</body>
</html>
"""


def build_final_report_html(
    *,
    summary: dict[str, Any],
    state: LiveWatchState,
    k_diagnostics: list[Any],
    early_window_extremes: list[Any],
    near_misses: list[Any],
    rtds: RTDSCollector,
    run_ended_ms: int,
) -> str:
    warnings = summary.get("warning_counts") or {}
    threshold_rows = build_threshold_report_rows(summary)
    paper_summary = summarize_paper_rows(state.paper_rows)
    paper_strategies = summary.get("paper_strategies") or summarize_paper_strategies(state.paper_rows, current_ts_ms=run_ended_ms)
    paper_exit_summary = summary.get("paper_exit_summary") or summarize_paper_exit_rows(state.paper_exit_rows, current_ts_ms=run_ended_ms)
    paper_strategy_exit_summary = summary.get("paper_strategy_exit_summary") or summarize_paper_exit_strategies(state.paper_exit_rows, current_ts_ms=run_ended_ms)
    persistence = summary.get("persistence") or state.persistence or {}
    paper_overall = paper_summary.get("overall") or {}
    paper_exit_overall = paper_exit_summary.get("overall") or {}
    recovery_rows = [
        {"metric": "official markouts", "count": len(state.markouts)},
        {"metric": "reached 0.30", "count": sum(1 for m in state.markouts if getattr(m, "reached_30", False))},
        {"metric": "reached 0.35", "count": sum(1 for m in state.markouts if getattr(m, "reached_35", False))},
        {"metric": "reached 0.40", "count": sum(1 for m in state.markouts if getattr(m, "reached_40", False))},
        {"metric": "recovered +5c", "count": sum(1 for m in state.markouts if getattr(m, "recovered_05", False))},
        {"metric": "recovered +10c", "count": sum(1 for m in state.markouts if getattr(m, "recovered_10", False))},
    ]
    rtds_stats = rtds.stats.to_summary()
    embedded_summary = json.dumps(summary, indent=2, sort_keys=True, default=str).replace("</", "<\\/")
    paper_rows = [row.to_dict() for row in state.paper_rows]
    paper_exit_rows = [row.to_dict() for row in state.paper_exit_rows]
    paper_position_rows = [dict(pos, strategy_id=row.get("strategy_id")) for row in paper_strategies for pos in (row.get("current_positions") or [])]
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>BTC 5m Local Final Report</title>
  <style>
    :root {{ color-scheme: light; --bg: #f8fafc; --card: #ffffff; --line: #d8e0ee; --text: #0f172a; --muted: #64748b; --accent: #0369a1; }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 28px; background: var(--bg); color: var(--text); font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
    header {{ margin-bottom: 18px; }}
    h1 {{ margin: 0 0 8px; font-size: 28px; letter-spacing: -0.03em; }}
    h2 {{ margin: 0 0 12px; color: var(--accent); font-size: 16px; text-transform: uppercase; letter-spacing: 0.08em; }}
    .muted {{ color: var(--muted); }}
    .badge {{ display: inline-block; padding: 3px 8px; border: 1px solid var(--accent); border-radius: 999px; color: var(--accent); font-size: 12px; font-weight: 700; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr)); gap: 14px; }}
    .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 14px; padding: 16px; box-shadow: 0 8px 24px rgba(15,23,42,.06); overflow-x: auto; }}
    .wide {{ grid-column: 1 / -1; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }}
    th, td {{ border-bottom: 1px solid var(--line); padding: 7px 8px; text-align: left; vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 700; white-space: nowrap; }}
    tr:last-child td {{ border-bottom: 0; }}
    .empty {{ color: var(--muted); font-style: italic; }}
    pre {{ white-space: pre-wrap; word-break: break-word; background: #eef2ff; border-radius: 10px; padding: 12px; }}
  </style>
</head>
<body>
  <header>
    <h1>BTC 5m Overreaction Final Report <span class="badge">RESEARCH ONLY</span></h1>
    <div class="muted">Self-contained local HTML. No server, external CSS, external JavaScript, charts, wallet, auth, keys, orders, trading, or real execution. Sim Paper PnL is fixed $100/signal diagnostics only.</div>
  </header>
  <main class="grid">
    <section class="card">
      <h2>Run</h2>
      {kv_table([
          ("Run start", fmt_utc_ms(state.started_at_ms)),
          ("Run end", fmt_utc_ms(run_ended_ms)),
          ("Duration", fmt_seconds((run_ended_ms - state.started_at_ms) / 1000.0 if run_ended_ms >= state.started_at_ms else None)),
      ])}
    </section>
    <section class="card">
      <h2>Summary</h2>
      {kv_table([
          ("Windows observed", summary.get("windows_observed", summary.get("n_windows", 0))),
          ("Valid K", f"{summary.get('windows_with_valid_k', 0)} / {summary.get('windows_observed', summary.get('n_windows', 0))}"),
          ("Missing K", summary.get("missing_k_windows", 0)),
          ("Missing open tick", summary.get("windows_missing_open_tick", 0)),
          ("Snapshots", summary.get("n_snapshots", summary.get("snapshots_total", 0))),
          ("Official signals", summary.get("n_signals", 0)),
          ("Chainlink ticks received", summary.get("chainlink_ticks_received", rtds_stats.get("chainlink_ticks_received", 0))),
          ("Chainlink ticks parsed", summary.get("chainlink_ticks_parsed", rtds_stats.get("chainlink_ticks_parsed", 0))),
          ("Chainlink parse errors", summary.get("chainlink_parse_errors", rtds_stats.get("chainlink_parse_errors", 0))),
          ("Warnings counted", sum(warnings.values())),
      ])}
    </section>
    <section class="card">
      <h2>Persistent Local State</h2>
      {kv_table([
          ("State", "ON" if persistence.get("enabled") else "OFF"),
          ("Saved signals", persistence.get("saved_signals", 0)),
          ("Saved positions", persistence.get("saved_positions", 0)),
          ("Open resumed positions", persistence.get("open_resumed_positions", 0)),
          ("Last saved", persistence.get("last_saved_at")),
          ("Monitoring gap", "Yes" if persistence.get("monitoring_gap") else "No"),
      ])}
    </section>
    <section class="card">
      <h2>Threshold Crossings</h2>
      {html_table(threshold_rows, headers=["threshold", "windows_crossed", "pct_windows_crossed", "pct_reached_030_after_cross", "pct_reached_035_after_cross", "pct_reached_040_after_cross", "pct_recovered_plus_05c", "pct_recovered_plus_10c"], empty_message="No threshold sweep rows generated.")}
    </section>
    <section class="card">
      <h2>Recovery Summary</h2>
      {html_table(recovery_rows, headers=["metric", "count"], empty_message="No recovery rows generated.")}
    </section>
    <section class="card wide">
      <h2>Strategy × Exit Policy · Final Sim PnL</h2>
      <p class="muted">Each signal opens independent simulated rows across exit policies. Entry = underdog ASK; exit/current mark = future underdog BID. Final Sim PnL is calculated only for filled simulated positions. No wallet, auth, orders, broker, real trading, or PnL claims.</p>
      {kv_table([("attempts", paper_exit_overall.get("attempts_count", paper_exit_overall.get("trades_count", 0))), ("filled positions", paper_exit_overall.get("filled_positions", paper_exit_overall.get("filled_trades", 0))), ("rejected attempts", paper_exit_overall.get("rejected_attempts", 0)), ("open", paper_exit_overall.get("open_positions", paper_exit_overall.get("open_trades", 0))), ("normalized", paper_exit_overall.get("normalized_positions", paper_exit_overall.get("normalized_trades", 0))), ("no exit", paper_exit_overall.get("no_exit_positions", paper_exit_overall.get("no_exit_trades", 0))), ("Hit Rate", paper_exit_overall.get("hit_rate")), ("Sim WR", paper_exit_overall.get("sim_win_rate")), ("Final Sim PnL", paper_exit_overall.get("total_final_sim_pnl"))])}
      {html_table(paper_strategy_exit_summary, headers=["strategy_id", "exit_policy", "exit_policy_display", "filled_positions", "open_positions", "normalized_positions", "no_exit_positions", "rejected_attempts", "hit_rate", "sim_win_rate", "total_final_sim_pnl", "current_target", "clean_trades"], empty_message="No explicit exit-policy paper summary rows generated.")}
      <h2 style="margin-top:16px;">paper_trades.csv preview</h2>
      {html_table(paper_exit_rows, headers=["trade_id", "signal_type", "exit_policy", "capital_allocated", "fill_status", "entry_ask", "contracts", "current_bid", "dynamic_target_bid", "dynamic_target_label", "normalization_hit", "exit_status", "no_exit_reason", "exit_bid", "exit_reason", "realized_sim_pnl", "live_mark_to_market_pnl", "clean_data"], empty_message="No explicit exit-policy paper trades generated.")}
    </section>
    <section class="card">
      <h2>Warnings</h2>
      {html_table([{"warning": key, "count": value} for key, value in sorted(warnings.items(), key=lambda kv: (-kv[1], kv[0]))], headers=["warning", "count"], empty_message="No warnings counted.")}
    </section>
    <section class="card">
      <h2>K Diagnostics</h2>
      {html_table([object_to_dict(row) for row in k_diagnostics], empty_message="No K diagnostic rows generated.")}
    </section>
    <section class="card wide">
      <h2>Official Signals</h2>
      {html_table([object_to_dict(row) for row in state.signals], empty_message="No official signals observed.")}
    </section>
    <section class="card wide">
      <h2>early_window_extremes</h2>
      {html_table([object_to_dict(row) for row in early_window_extremes], empty_message="No early_window_extremes rows generated.")}
    </section>
    <section class="card wide">
      <h2>near_misses</h2>
      {html_table([object_to_dict(row) for row in near_misses], empty_message="No near_misses rows generated.")}
    </section>
    <section class="card wide">
      <h2>Observer Summary JSON</h2>
      <pre>{h(json.dumps(summary, indent=2, sort_keys=True, default=str))}</pre>
    </section>
  </main>
  <script type="application/json" id="observer-summary">{embedded_summary}</script>
</body>
</html>
"""


def build_threshold_report_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    sweep = summary.get("threshold_sweep") or {}
    rows: list[dict[str, Any]] = []
    for threshold in (0.70, 0.75, 0.80, 0.85, 0.90):
        key = f"{threshold:.2f}"
        row = dict(sweep.get(key) or {})
        row["threshold"] = key
        row.setdefault("windows_crossed", (summary.get("thresholds_crossed_counts") or {}).get(key, 0))
        rows.append(row)
    return rows


def render_current_alert(signal: Any | None) -> str:
    if not signal:
        return '<p class="empty">Current alert: none.</p>'
    return kv_table([
        ("Current alert", "OFFICIAL SIGNAL ALERT | RESEARCH ONLY"),
        ("Signal ID", signal.get("signal_id") if isinstance(signal, dict) else getattr(signal, "signal_id", None)),
        ("Window", signal.get("market_slug") if isinstance(signal, dict) else getattr(signal, "market_slug", None)),
        ("Favored", signal.get("favored_outcome") if isinstance(signal, dict) else getattr(signal, "favored_outcome", None)),
        ("Underdog", signal.get("underdog_outcome") if isinstance(signal, dict) else getattr(signal, "underdog_outcome", None)),
        ("Reason", signal.get("reason") if isinstance(signal, dict) else getattr(signal, "reason", None)),
    ])


def kv_table(rows: list[tuple[str, Any]]) -> str:
    body = "".join(f"<tr><th>{h(label)}</th><td>{h(format_html_value(value))}</td></tr>" for label, value in rows)
    return f"<table><tbody>{body}</tbody></table>"


def html_table(rows: list[dict[str, Any]], headers: list[str] | None = None, *, empty_message: str) -> str:
    if not rows:
        return f'<p class="empty">{h(empty_message)}</p>'
    if headers is None:
        headers = sorted({key for row in rows for key in row.keys()})
    header_html = "".join(f"<th>{h(header)}</th>" for header in headers)
    body = []
    for row in rows:
        body.append("<tr>" + "".join(f"<td>{h(format_html_value(row.get(header)))}</td>" for header in headers) + "</tr>")
    return f"<table><thead><tr>{header_html}</tr></thead><tbody>{''.join(body)}</tbody></table>"



def html_table_rich(rows: list[dict[str, Any]], headers: list[str] | None = None, *, empty_message: str) -> str:
    if not rows:
        return f'<p class="empty">{h(empty_message)}</p>'
    if headers is None:
        headers = sorted({key for row in rows for key in row.keys()})
    header_html = "".join(f"<th>{h(header)}</th>" for header in headers)
    body = []
    for row in rows:
        cells = []
        for header in headers:
            value = row.get(header)
            if isinstance(value, tuple) and len(value) == 2:
                css_class, display_value = value
                cells.append(f'<td class="{h(css_class)}">{h(format_html_value(display_value))}</td>')
            else:
                cells.append(f"<td>{h(format_html_value(value))}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><thead><tr>{header_html}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def object_to_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return dict(value)
    return dict(getattr(value, "__dict__", {}))



def parse_optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fmt_percent_cell(value: Any) -> str:
    number = parse_optional_float(value)
    if number is None:
        return "n/a"
    return f"{number * 100:.1f}%"


def fmt_price_cell(value: Any) -> str:
    number = parse_optional_float(value)
    if number is None:
        return "n/a"
    return f"{number:.3f}"


def pnl_class(value: Any) -> str:
    number = parse_optional_float(value)
    if number is None or abs(number) < 1e-12:
        return "neutral"
    return "pos" if number > 0 else "neg"

def format_html_value(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, sort_keys=True, default=str)
    return str(value)


def h(value: Any) -> str:
    return html.escape(format_html_value(value), quote=True)


def compact_warning_summary(counter: Counter[str]) -> str:
    if not counter:
        return "none"
    display = display_warning_counter(counter)
    top = ", ".join(f"{key}={value}" for key, value in display.most_common(6))
    return f"{sum(counter.values())} counted ({top})"


def fmt_interval_seconds(value: float) -> str:
    return f"{value:.0f}s" if float(value).is_integer() else f"{value:.1f}s"


def is_number_at_least(value: Any, threshold: Any) -> bool:
    try:
        return float(value) >= float(threshold)
    except (TypeError, ValueError):
        return False


def yes_no_bool(value: Any) -> str:
    return "yes" if bool(value) else "no"


def dashboard_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>BTC 5m Overreaction Monitor</title>
  <style>
    body { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; margin: 24px; background: #0b1020; color: #eef2ff; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }
    .card { border: 1px solid #26314f; border-radius: 12px; padding: 16px; background: #121a2f; }
    h1 { font-size: 20px; }
    h2 { font-size: 15px; color: #93c5fd; }
    pre { white-space: pre-wrap; word-break: break-word; }
    .muted { color: #94a3b8; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { border-bottom: 1px solid #26314f; padding: 6px; text-align: left; }
    th { color: #93c5fd; }
  </style>
</head>
<body>
  <h1>BTC 5m Overreaction Monitor <span class="muted">| RESEARCH ONLY</span></h1>
  <p id="updated" class="muted">Waiting for live_state.json...</p>
  <div class="grid">
    <section class="card"><h2>Window</h2><pre id="window"></pre></section>
    <section class="card"><h2>State</h2><pre id="state"></pre></section>
    <section class="card"><h2>Polymarket</h2><pre id="polymarket"></pre></section>
    <section class="card"><h2>Signals / Markouts</h2><pre id="signals"></pre></section>
    <section class="card"><h2>Strategy × Exit Policy · Final Sim PnL</h2><p class="muted">Filled $100 paper positions only · entry ASK → exit/current BID · simulated only · no real execution</p><div id="paper-strategies"></div></section>
    <section class="card"><h2>Data Quality</h2><pre id="quality"></pre></section>
  </div>
  <script>
    const put = (id, value) => { document.getElementById(id).textContent = JSON.stringify(value ?? {}, null, 2); };
    function paperTable(rows) {
      const headers = ['strategy_id','exit_policy','filled_positions','open_positions','normalized_positions','no_exit_positions','rejected_attempts','hit_rate','sim_win_rate','total_final_sim_pnl','current_target','clean_trades'];
      if (!rows || !rows.length) return '<p class="muted">No paper strategy rows yet.</p>';
      const esc = (v) => String(v ?? 'n/a').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
      return '<table><thead><tr>' + headers.map(h => '<th>' + esc(h) + '</th>').join('') + '</tr></thead><tbody>' + rows.map(r => '<tr>' + headers.map(h => '<td>' + esc(r[h]) + '</td>').join('') + '</tr>').join('') + '</tbody></table>';
    }
    async function refresh() {
      try {
        const res = await fetch('live_state.json?ts=' + Date.now(), { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        document.getElementById('updated').textContent = 'Updated ' + (data.updated_at_utc || 'unknown');
        put('window', data.window);
        put('state', data.state);
        put('polymarket', data.polymarket);
        put('signals', { signals: data.signals, active_markouts: data.active_markouts });
        document.getElementById('paper-strategies').innerHTML = paperTable(data.paper_strategy_exit_summary);
        put('quality', data.data_quality);
      } catch (err) {
        document.getElementById('updated').textContent = 'Waiting for live_state.json (' + err.message + ')';
      }
    }
    refresh();
    setInterval(refresh, 1000);
  </script>
</body>
</html>
"""


def next_window_slug(window: BTC5MMarketWindow) -> str:
    if window.end_ts is None:
        return "pending"
    return f"btc-updown-5m-{int(window.end_ts)}"


def stale_feed_warnings(snapshot: MarketSnapshot, *, now_ms: int | None = None, stale_after_ms: int = STALE_FEED_AFTER_MS) -> list[str]:
    now = int(now_ms if now_ms is not None else snapshot.ts_ms)
    warnings: list[str] = []
    if snapshot.chainlink_ts_source is None:
        warnings.append("chainlink_feed_missing")
    elif now - int(snapshot.chainlink_ts_source) > stale_after_ms:
        warnings.append("chainlink_feed_stale")
    if snapshot.binance_ts_source is not None and now - int(snapshot.binance_ts_source) > stale_after_ms:
        warnings.append("binance_feed_stale")
    return warnings


def add_feed_warnings(counter: Counter[str], snapshot: MarketSnapshot, *, now_ms: int | None = None) -> None:
    add_warning_counts(counter, stale_feed_warnings(snapshot, now_ms=now_ms))


def add_warning_counts(counter: Counter[str], warnings: Iterable[str]) -> None:
    for warning in warnings or []:
        counter[str(warning)] += 1


def favored_underdog(snapshot: MarketSnapshot) -> tuple[str, Any, str, Any]:
    if snapshot.down.mid is None or (snapshot.up.mid is not None and snapshot.up.mid >= snapshot.down.mid):
        return "Up", snapshot.up, "Down", snapshot.down
    return "Down", snapshot.down, "Up", snapshot.up


def format_book_row(side: str, book: Any) -> str:
    token = str(getattr(book, "token_id", ""))[:10]
    return f"{side:<5} {token:<10} {fmt_float(getattr(book, 'best_bid', None), 3):>6} {fmt_float(getattr(book, 'best_ask', None), 3):>7} {fmt_float(getattr(book, 'mid', None), 3):>7} {fmt_float(getattr(book, 'spread', None), 3):>7} {fmt_float(getattr(book, 'top_ask_size', None), 2):>8}"


def mid_sum_warning(value: float | None) -> str:
    if value is None:
        return "WARN missing"
    if not 0.85 <= value <= 1.15:
        return "WARN outside [0.85,1.15]"
    return "OK"


def fmt_float(value: Any, digits: int) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def fmt_seconds(value: float | None) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):.1f}s"
    except (TypeError, ValueError):
        return "n/a"


def fmt_whole_seconds(value: float | None) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{int(round(float(value)))}s"
    except (TypeError, ValueError, OverflowError):
        return "n/a"


def fmt_utc_ms(value: int | float | None) -> str:
    if value is None:
        return "n/a"
    try:
        return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError, OSError, OverflowError):
        return "n/a"


def fmt_utc_ts(value: int | float | None) -> str:
    if value is None:
        return "n/a"
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError, OSError, OverflowError):
        return "n/a"



def fmt_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value) * 100:.0f}%"
    except (TypeError, ValueError):
        return "n/a"


def fmt_signed(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):+.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def fmt_money(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"${float(value):+,.2f}"
    except (TypeError, ValueError):
        return "n/a"


def fmt_pct_points(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{float(value):+.1f}%"
    except (TypeError, ValueError):
        return "n/a"


def yes_no(value: bool) -> str:
    return "yes" if value else "no"


if __name__ == "__main__":
    raise SystemExit(main())
