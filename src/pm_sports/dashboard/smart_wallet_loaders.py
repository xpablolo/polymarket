"""Local artifact loaders for the smart-wallet research dashboard.

These helpers deliberately avoid Streamlit imports so they stay easy to test.
They only read local CSV/JSON/Markdown artifacts and never mutate report files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pandas as pd

RUN_ARTIFACT_FILES: dict[str, str] = {
    "metadata_json": "smart_wallet_collection_metadata.json",
    "positions_df": "smart_wallet_positions.csv",
    "trades_df": "smart_wallet_trades.csv",
    "profiles_df": "smart_wallet_profiles.csv",
    "systematic_features_df": "smart_wallet_systematic_features.csv",
    "markouts_df": "smart_wallet_trade_markouts.csv",
    "markout_summary_df": "smart_wallet_markout_summary.csv",
    "snapshot_coverage_json": "smart_wallet_snapshot_coverage.json",
    "snapshot_coverage_df": "smart_wallet_snapshot_coverage.csv",
    "required_assets_df": "smart_wallet_required_snapshot_assets.csv",
    "required_windows_df": "smart_wallet_required_snapshot_windows.csv",
    "manifest_json": "smart_wallet_snapshot_manifest.json",
    "report_md": "smart_wallet_report.md",
    "markout_report_md": "smart_wallet_markout_report.md",
    "systematic_report_md": "smart_wallet_systematic_report.md",
    "snapshot_coverage_report_md": "smart_wallet_snapshot_coverage_report.md",
    "snapshot_collection_plan_md": "smart_wallet_snapshot_collection_plan.md",
}

BATCH_ARTIFACT_FILES: dict[str, str] = {
    "batch_summary_df": "smart_wallet_batch_summary.csv",
    "batch_report_md": "smart_wallet_batch_report.md",
    "research_conclusions_md": "smart_wallet_research_conclusions.md",
}

UNIVERSE_ARTIFACT_FILES: dict[str, str] = {
    "universe_metadata_json": "universe_campaign_metadata.json",
    "discovered_markets_df": "discovered_markets.csv",
    "market_collection_summary_df": "universe_market_collection_summary.csv",
    "universe_trades_df": "universe_trades.parquet",
    "universe_trades_csv_df": "universe_trades.csv",
    "universe_wallets_raw_df": "universe_wallets_raw.csv",
    "universe_errors_df": "universe_errors.csv",
    "universe_market_features_df": "smart_wallet_universe_market_features.csv",
    "universe_wallet_features_df": "smart_wallet_universe_wallet_features.csv",
    "universe_strategy_features_df": "smart_wallet_universe_strategy_features.csv",
    "universe_watchlist_df": "smart_wallet_universe_watchlist.csv",
    "universe_conclusions_md": "smart_wallet_universe_conclusions.md",
}

_JSON_KEYS = {"metadata_json", "snapshot_coverage_json", "manifest_json", "universe_metadata_json"}
_TEXT_KEYS = {
    "report_md",
    "markout_report_md",
    "systematic_report_md",
    "snapshot_coverage_report_md",
    "snapshot_collection_plan_md",
    "batch_report_md",
    "research_conclusions_md",
    "universe_conclusions_md",
}
_DF_KEYS = {key for key in [*RUN_ARTIFACT_FILES, *BATCH_ARTIFACT_FILES, *UNIVERSE_ARTIFACT_FILES] if key.endswith("_df")}

COLUMN_ALIASES: dict[str, str] = {
    "conditionid": "condition_id",
    "condition_id": "condition_id",
    "proxywallet": "proxy_wallet",
    "proxy_wallet": "proxy_wallet",
    "currentvalue": "current_value",
    "current_value": "current_value",
    "cashpnl": "cash_pnl",
    "cash_pnl": "cash_pnl",
    "totalbought": "total_bought",
    "total_bought": "total_bought",
    "realizedpnl": "realized_pnl",
    "realized_pnl": "realized_pnl",
    "totalpnl": "total_pnl",
    "total_pnl": "total_pnl",
    "avgprice": "avg_price",
    "avg_price": "avg_price",
    "currprice": "curr_price",
    "curr_price": "curr_price",
    "outcomeindex": "outcome_index",
    "outcome_index": "outcome_index",
    "transactionhash": "transaction_hash",
    "transaction_hash": "transaction_hash",
    "eventslug": "event_slug",
    "event_slug": "event_slug",
    "tradetimestamp": "trade_timestamp",
    "trade_timestamp": "trade_timestamp",
    "targettimestamp": "target_timestamp",
    "target_timestamp": "target_timestamp",
    "matchedsnapshottimestamp": "matched_snapshot_timestamp",
    "matched_snapshot_timestamp": "matched_snapshot_timestamp",
    "matchstatus": "match_status",
    "match_status": "match_status",
    "matchlatencyseconds": "match_latency_seconds",
    "match_latency_seconds": "match_latency_seconds",
}

NUMERIC_COLUMNS = {
    "asset_intersection_count",
    "avg_price",
    "avg_signed_markout_60s",
    "avg_signed_markout_300s",
    "avg_signed_markout_900s",
    "avg_signed_markout_3600s",
    "avg_trade_size",
    "buy_trades",
    "cash_pnl",
    "compatible_snapshots",
    "curr_price",
    "current_size",
    "current_value",
    "files_loaded_count",
    "future_best_ask",
    "future_best_bid",
    "future_mid",
    "future_spread",
    "gross_volume",
    "hit_rate_300s",
    "markout_readiness_score",
    "markout_score",
    "markout_score_300s",
    "markouts",
    "median_signed_markout_300s",
    "missing_trade_assets_count",
    "n_marked_trades",
    "n_marked_trades_300s",
    "n_missing_markouts",
    "n_snapshots",
    "n_trades",
    "n_unique_snapshot_assets",
    "n_unique_trade_assets",
    "notional_markout",
    "notional_markout_300s",
    "ok_markouts",
    "outcome_index",
    "positions",
    "price",
    "profiles",
    "raw_positions_count",
    "raw_trades_count",
    "realized_pnl",
    "relevant_snapshots_in_trade_window_count",
    "relevant_snapshots_missing_bbo_count",
    "relevant_snapshots_with_bbo_count",
    "required_assets_count",
    "sell_trades",
    "signed_markout",
    "signed_markout_bps_or_pp",
    "size",
    "snapshots_for_condition_count",
    "total_bought",
    "total_buy_size",
    "total_pnl",
    "total_sell_size",
    "total_trade_size",
    "trades",
    "volume_weighted_markout_300s",
    "vw_markout_300s",
    "vwap_buy",
    "vwap_sell",
    "wallet_activity_score",
    "pnl_quality_score",
}

BOOL_COLUMNS = {
    "capped_by_safety",
    "has_snapshot_coverage",
    "has_time_overlap",
    "max_pages_reached",
    "network_used",
    "smart_wallet_candidate",
    "timestamp_overlap",
    "verified",
}

NUMERIC_COLUMNS.update(
    {
        "active_duration_seconds",
        "buy_sell_balance",
        "dominant_side_ratio",
        "interarrival_cv",
        "median_interarrival_seconds",
        "median_trade_size",
        "n_assets",
        "n_markets",
        "n_outcomes",
        "pnl_per_gross_volume",
        "price_band_max",
        "price_band_min",
        "price_band_width",
        "repeated_size_ratio",
        "std_trade_size",
        "systematic_behavior_score",
        "total_size",
        "trade_size_cv",
        "trades_per_hour",
        "unique_price_levels",
        "active_wallets_ge_5",
        "active_wallets_ge_10",
        "active_wallets_ge_25",
        "active_wallets_ge_50",
        "active_wallets_ge_100",
        "avg_trade_size",
        "dominant_market_gross_volume",
        "dominant_market_gross_volume_ratio",
        "dominant_market_trade_ratio",
        "dominant_market_trades",
        "elapsed_seconds",
        "gross_volume_collected",
        "market_concentration_hhi",
        "market_volume_concentration_hhi",
        "markets_attempted",
        "markets_failed",
        "markets_partial",
        "markets_selected",
        "markets_succeeded",
        "median_interarrival_seconds",
        "n_categories_seen",
        "n_markets_seen",
        "pages_failed",
        "pages_fetched",
        "pagination_offset_caps_detected",
        "target_wallets",
        "total_gross_volume",
        "total_trades",
        "total_trades_collected",
        "total_unique_wallets",
        "trades_collected",
        "trades_fetched_raw",
        "trades_written_new",
        "universe_research_score",
        "unique_wallets",
        "unique_wallets_after_market",
        "volume",
        "liquidity",
    }
)

BOOL_COLUMNS.update({"low_sample", "no_trades_found", "selected_for_collection", "target_reached", "partial", "pagination_offset_cap_detected", "closed", "active"})


def discover_smart_wallet_runs(base_dir: Path) -> list[Path]:
    """Return run directories with smart-wallet artifacts, excluding batch roots.

    The search is recursive so individual run folders inside a batch can be
    selected, but directories that are themselves batch summaries are excluded.
    """
    base = Path(base_dir)
    if not base.exists() or not base.is_dir():
        return []

    candidates = [base, *[path for path in base.rglob("*") if path.is_dir()]]
    runs: list[Path] = []
    for candidate in candidates:
        if _is_batch_dir(candidate):
            continue
        if (candidate / RUN_ARTIFACT_FILES["report_md"]).exists() or (candidate / RUN_ARTIFACT_FILES["profiles_df"]).exists():
            runs.append(candidate)
    return _sort_paths_unique(runs)


def discover_batch_runs(base_dir: Path) -> list[Path]:
    """Return directories containing a smart-wallet batch summary."""
    base = Path(base_dir)
    if not base.exists() or not base.is_dir():
        return []
    batches = [path.parent for path in base.rglob(BATCH_ARTIFACT_FILES["batch_summary_df"])]
    return _sort_paths_unique(batches)


def discover_universe_runs(base_dir: Path) -> list[Path]:
    """Return directories containing universe-scale smart-wallet artifacts."""
    base = Path(base_dir)
    if not base.exists() or not base.is_dir():
        return []
    markers = [
        UNIVERSE_ARTIFACT_FILES["universe_metadata_json"],
        UNIVERSE_ARTIFACT_FILES["universe_wallet_features_df"],
        UNIVERSE_ARTIFACT_FILES["universe_watchlist_df"],
    ]
    paths: list[Path] = []
    for marker in markers:
        paths.extend(path.parent for path in base.rglob(marker))
    if any((base / marker).exists() for marker in markers):
        paths.append(base)
    return _sort_paths_unique(paths)


def load_run_artifacts(run_dir: Path) -> dict[str, Any]:
    """Load all known local artifacts for one smart-wallet run.

    Missing files return empty DataFrames, empty dicts, or empty strings. Parse
    errors are represented as small in-memory error payloads; source files are
    never modified.
    """
    run_path = Path(run_dir)
    artifacts: dict[str, Any] = {"run_dir": run_path}
    for key, filename in RUN_ARTIFACT_FILES.items():
        path = run_path / filename
        if key in _DF_KEYS:
            artifacts[key] = _read_csv(path)
        elif key in _JSON_KEYS:
            artifacts[key] = _read_json(path)
        elif key in _TEXT_KEYS:
            artifacts[key] = _read_text(path)
        else:
            artifacts[key] = None
    return artifacts


def load_batch_artifacts(batch_dir: Path) -> dict[str, Any]:
    """Load local artifacts for a smart-wallet batch run."""
    batch_path = Path(batch_dir)
    artifacts: dict[str, Any] = {"batch_dir": batch_path}
    for key, filename in BATCH_ARTIFACT_FILES.items():
        path = batch_path / filename
        if key in _DF_KEYS:
            artifacts[key] = _read_csv(path)
        elif key in _TEXT_KEYS:
            artifacts[key] = _read_text(path)
        else:
            artifacts[key] = None
    return artifacts


def load_universe_artifacts(universe_dir: Path) -> dict[str, Any]:
    """Load local artifacts for a universe-scale smart-wallet campaign."""
    universe_path = Path(universe_dir)
    artifacts: dict[str, Any] = {"universe_dir": universe_path}
    for key, filename in UNIVERSE_ARTIFACT_FILES.items():
        path = universe_path / filename
        if key == "universe_trades_df" and not path.exists():
            # CSV fallback uses a separate key internally, but callers should
            # still receive one canonical universe_trades_df frame.
            artifacts[key] = _read_table(universe_path / UNIVERSE_ARTIFACT_FILES["universe_trades_csv_df"])
            continue
        if key == "universe_trades_csv_df":
            continue
        if key in _DF_KEYS:
            artifacts[key] = _read_table(path)
        elif key in _JSON_KEYS:
            artifacts[key] = _read_json(path)
        elif key in _TEXT_KEYS:
            artifacts[key] = _read_text(path)
        else:
            artifacts[key] = None
    return artifacts


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy with stable snake_case columns and safe scalar types."""
    if df is None:
        return pd.DataFrame()

    normalized = df.copy()
    renamed_columns: list[str] = []
    seen: dict[str, int] = {}
    for column in normalized.columns:
        base_name = COLUMN_ALIASES.get(_to_snake(str(column)), _to_snake(str(column)))
        count = seen.get(base_name, 0)
        seen[base_name] = count + 1
        renamed_columns.append(base_name if count == 0 else f"{base_name}_{count + 1}")
    normalized.columns = renamed_columns

    for column in sorted(NUMERIC_COLUMNS.intersection(normalized.columns)):
        normalized[column] = pd.to_numeric(normalized[column], errors="coerce")

    for column in sorted(BOOL_COLUMNS.intersection(normalized.columns)):
        normalized[column] = normalized[column].map(_coerce_bool).astype(object)

    return normalized


def _read_csv(path: Path) -> pd.DataFrame:
    return _read_table(path)


def _read_table(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        if path.suffix == ".parquet":
            return normalize_columns(pd.read_parquet(path))
        return normalize_columns(pd.read_csv(path))
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    except Exception as exc:  # pragma: no cover - defensive loader path
        return pd.DataFrame([{"_load_error": f"{type(exc).__name__}: {exc}", "_path": str(path)}])


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"value": data}
    except Exception as exc:  # pragma: no cover - defensive loader path
        return {"_load_error": f"{type(exc).__name__}: {exc}", "_path": str(path)}


def _read_text(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception as exc:  # pragma: no cover - defensive loader path
        return f"Unable to read {path}: {type(exc).__name__}: {exc}"


def _is_batch_dir(path: Path) -> bool:
    return path.name.startswith("batch_") or (path / BATCH_ARTIFACT_FILES["batch_summary_df"]).exists()


def _sort_paths_unique(paths: list[Path]) -> list[Path]:
    unique = {path.resolve(): path for path in paths}
    return sorted(
        unique.values(),
        key=lambda path: (_safe_mtime(path), path.name),
        reverse=True,
    )


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _to_snake(value: str) -> str:
    stripped = value.strip()
    stripped = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stripped)
    stripped = re.sub(r"[^0-9a-zA-Z]+", "_", stripped)
    stripped = re.sub(r"_+", "_", stripped).strip("_").lower()
    return stripped


def _coerce_bool(value: Any) -> bool | None:
    if pd.isna(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y", "ready"}:
        return True
    if text in {"false", "0", "no", "n", "", "none", "nan"}:
        return False
    return None
