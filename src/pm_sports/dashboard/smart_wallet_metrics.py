"""Metrics and conservative research-gate logic for smart-wallet dashboards."""

from __future__ import annotations

import math
from typing import Any

import pandas as pd

READY_FOR_MARKOUTS = "READY_FOR_MARKOUTS"
ASSET_INTERSECTION_AND_TIME_OVERLAP = "ASSET_INTERSECTION_AND_TIME_OVERLAP"
NO_ASSET_INTERSECTION = "NO_ASSET_INTERSECTION"
NO_OK_MARKOUTS = "NO_OK_MARKOUTS"
INSUFFICIENT_TIME_OVERLAP = "INSUFFICIENT_LOCAL_SNAPSHOT_TIME_OVERLAP"


def compute_research_gate(artifacts: dict[str, Any]) -> dict[str, Any]:
    """Compute a conservative descriptive research gate for one run.

    Gate 0 is intentionally descriptive only. Gate 1 requires all three pieces
    requested by the research workflow: asset intersection, time overlap or a
    READY_FOR_MARKOUTS signal, and at least one OK markout. Higher gates require
    materially larger marked samples and still remain diagnostic, not alpha.
    """
    coverage = _coverage_payload(artifacts)
    markouts_df = _df(artifacts, "markouts_df")
    summary_df = _df(artifacts, "markout_summary_df")

    ok_markouts = _ok_markout_count(markouts_df, summary_df)
    markout_rows = len(markouts_df) if not markouts_df.empty else int(_numeric(summary_df.get("n_trades", pd.Series(dtype=float)).sum(), 0))
    missing_rate = 1.0 - (ok_markouts / markout_rows) if markout_rows else 1.0
    asset_intersection_count = int(_numeric(coverage.get("asset_intersection_count"), 0))
    likely_failure_reason = str(coverage.get("likely_failure_reason") or "").strip()
    recommended_next_action = str(coverage.get("recommended_next_action") or "").strip()
    time_ready = _has_time_overlap_or_ready(coverage, _df(artifacts, "required_windows_df"))

    blockers: list[str] = []
    if asset_intersection_count <= 0:
        blockers.append(likely_failure_reason or NO_ASSET_INTERSECTION)
    if not time_ready:
        blockers.append(INSUFFICIENT_TIME_OVERLAP)
    if ok_markouts <= 0:
        blockers.append(NO_OK_MARKOUTS)

    if blockers:
        return {
            "level": 0,
            "label": "Gate 0 — descriptive wallet-level flow",
            "status": "descriptive_only",
            "variant": "warning",
            "summary": "Existing artifacts describe wallet-level flow, positions, trades, and profiles only.",
            "blocker": _dedupe_join(blockers),
            "asset_intersection_count": asset_intersection_count,
            "time_overlap_ready": bool(time_ready),
            "ok_markouts": ok_markouts,
            "markout_rows": markout_rows,
            "missing_markout_rate": missing_rate,
            "likely_failure_reason": likely_failure_reason,
            "recommended_next_action": recommended_next_action,
            "requirements": [
                "asset_intersection_count > 0",
                "local snapshot time overlap or READY_FOR_MARKOUTS",
                "ok_markouts > 0",
            ],
        }

    wallets_with_markouts = _wallets_with_markouts(summary_df, markouts_df)
    unique_conditions = _unique_conditions(markouts_df, summary_df, _df(artifacts, "trades_df"))
    level = 1
    label = "Gate 1 — markout-ready diagnostic sample"
    status = "diagnostic_markouts_available"
    variant = "success"
    summary = "Local artifacts contain at least one OK markout for intersecting assets and time windows."

    if ok_markouts >= 30 and wallets_with_markouts >= 3 and missing_rate <= 0.50:
        level = 2
        label = "Gate 2 — sample-qualified markout diagnostics"
        status = "sample_qualified_diagnostics"
        summary = "Marked sample is large enough for diagnostic comparison, still not proof of tradable alpha."

    if level >= 2 and unique_conditions >= 3 and ok_markouts >= 100 and missing_rate <= 0.35:
        level = 3
        label = "Gate 3 — multi-market diagnostic coverage"
        status = "multi_market_diagnostics"
        summary = "Multiple conditions have marked samples; this remains research evidence, not execution readiness."

    return {
        "level": level,
        "label": label,
        "status": status,
        "variant": variant,
        "summary": summary,
        "blocker": "",
        "asset_intersection_count": asset_intersection_count,
        "time_overlap_ready": bool(time_ready),
        "ok_markouts": ok_markouts,
        "markout_rows": markout_rows,
        "missing_markout_rate": missing_rate,
        "likely_failure_reason": likely_failure_reason,
        "recommended_next_action": recommended_next_action,
        "wallets_with_markouts": wallets_with_markouts,
        "unique_conditions": unique_conditions,
        "requirements": [
            "asset_intersection_count > 0",
            "local snapshot time overlap or READY_FOR_MARKOUTS",
            "ok_markouts > 0",
        ],
    }


def summarize_artifacts(artifacts: dict[str, Any]) -> dict[str, int | float | str]:
    """Return counts used by the dashboard overview."""
    coverage = _coverage_payload(artifacts)
    markouts_df = _df(artifacts, "markouts_df")
    summary_df = _df(artifacts, "markout_summary_df")
    required_assets_df = _df(artifacts, "required_assets_df")
    required_windows_df = _df(artifacts, "required_windows_df")
    required_assets_count = int(_numeric(coverage.get("required_assets_count"), len(required_assets_df)))
    if required_assets_count <= 0 and not required_assets_df.empty:
        required_assets_count = len(required_assets_df)
    return {
        "positions": len(_df(artifacts, "positions_df")),
        "trades": len(_df(artifacts, "trades_df")),
        "profiles": len(_df(artifacts, "profiles_df")),
        "markout_rows": len(markouts_df),
        "ok_markouts": _ok_markout_count(markouts_df, summary_df),
        "asset_intersection_count": int(_numeric(coverage.get("asset_intersection_count"), 0)),
        "n_snapshots": int(_numeric(coverage.get("n_snapshots"), 0)),
        "required_assets": required_assets_count,
        "required_windows": len(required_windows_df),
        "likely_failure_reason": str(coverage.get("likely_failure_reason") or ""),
    }


def add_research_scores(profiles_df: pd.DataFrame, gate: dict[str, Any] | None = None) -> pd.DataFrame:
    """Add optional research heuristic scores, explicitly not alpha scores."""
    if profiles_df is None or profiles_df.empty:
        return pd.DataFrame() if profiles_df is None else profiles_df.copy()

    df = profiles_df.copy()
    for column in ["n_trades", "gross_volume", "realized_pnl", "total_pnl", "n_marked_trades_300s", "hit_rate_300s"]:
        if column not in df.columns:
            df[column] = 0.0
        df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0.0)

    trade_component = _scaled_log(df["n_trades"])
    volume_component = _scaled_log(df["gross_volume"])
    df["wallet_activity_score"] = ((trade_component * 0.55) + (volume_component * 0.45)).round(1)

    realized_strength = _scaled_signed(df["realized_pnl"])
    realized_ratio = (df["realized_pnl"].abs() / (df["total_pnl"].abs() + 1e-9)).clip(upper=1.0) * 100.0
    df["pnl_quality_score"] = ((realized_strength * 0.55) + (realized_ratio * 0.45)).round(1)

    marked_component = (df["n_marked_trades_300s"].clip(lower=0, upper=10) / 10.0) * 75.0
    hit_component = df["hit_rate_300s"].clip(lower=0, upper=1) * 25.0
    fallback_gate = float((gate or {}).get("level", 0)) * 12.5
    readiness = marked_component + hit_component
    if float(readiness.max() if len(readiness) else 0.0) <= 0.0:
        readiness = pd.Series([fallback_gate] * len(df), index=df.index)
    df["markout_readiness_score"] = readiness.clip(lower=0, upper=100).round(1)
    return df


def _coverage_payload(artifacts: dict[str, Any]) -> dict[str, Any]:
    payload = artifacts.get("snapshot_coverage_json")
    if isinstance(payload, dict) and payload:
        return payload
    coverage_df = _df(artifacts, "snapshot_coverage_df")
    if not coverage_df.empty:
        return coverage_df.iloc[0].dropna().to_dict()
    return {}


def _has_time_overlap_or_ready(coverage: dict[str, Any], required_windows_df: pd.DataFrame) -> bool:
    signals = {
        str(coverage.get("recommended_next_action") or "").upper(),
        str(coverage.get("likely_failure_reason") or "").upper(),
    }
    if READY_FOR_MARKOUTS in signals or ASSET_INTERSECTION_AND_TIME_OVERLAP in signals:
        return True
    if _as_bool(coverage.get("timestamp_overlap")):
        return True
    assets_with_time_overlap = coverage.get("assets_with_time_overlap")
    if isinstance(assets_with_time_overlap, list) and len(assets_with_time_overlap) > 0:
        return True
    if not required_windows_df.empty and "has_time_overlap" in required_windows_df.columns:
        return bool(required_windows_df["has_time_overlap"].fillna(False).astype(bool).any())
    return False


def _ok_markout_count(markouts_df: pd.DataFrame, summary_df: pd.DataFrame) -> int:
    if not markouts_df.empty and "match_status" in markouts_df.columns:
        return int(markouts_df["match_status"].astype(str).str.upper().eq("OK").sum())
    if not summary_df.empty and "n_marked_trades" in summary_df.columns:
        return int(pd.to_numeric(summary_df["n_marked_trades"], errors="coerce").fillna(0).sum())
    if not summary_df.empty and "n_marked_trades_300s" in summary_df.columns:
        return int(pd.to_numeric(summary_df["n_marked_trades_300s"], errors="coerce").fillna(0).sum())
    return 0


def _wallets_with_markouts(summary_df: pd.DataFrame, markouts_df: pd.DataFrame) -> int:
    if not summary_df.empty and "n_marked_trades" in summary_df.columns:
        marked = pd.to_numeric(summary_df["n_marked_trades"], errors="coerce").fillna(0)
        return int((marked > 0).sum())
    if not markouts_df.empty and {"proxy_wallet", "match_status"}.issubset(markouts_df.columns):
        ok = markouts_df[markouts_df["match_status"].astype(str).str.upper().eq("OK")]
        return int(ok["proxy_wallet"].nunique())
    return 0


def _unique_conditions(*frames: pd.DataFrame) -> int:
    values: set[str] = set()
    for frame in frames:
        if not frame.empty and "condition_id" in frame.columns:
            values.update(str(item) for item in frame["condition_id"].dropna().unique() if str(item).strip())
    return len(values)


def _df(artifacts: dict[str, Any], key: str) -> pd.DataFrame:
    value = artifacts.get(key)
    return value if isinstance(value, pd.DataFrame) else pd.DataFrame()


def _numeric(value: Any, default: float = 0.0) -> float:
    if isinstance(value, pd.Series):
        value = value.iloc[0] if len(value) else default
    try:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"true", "1", "yes", "y", "ready"}


def _dedupe_join(values: list[str]) -> str:
    output: list[str] = []
    for value in values:
        if value and value not in output:
            output.append(value)
    return "; ".join(output)


def _scaled_log(series: pd.Series) -> pd.Series:
    values = series.clip(lower=0).map(lambda item: math.log1p(float(item)))
    return _scale_0_100(values)


def _scaled_signed(series: pd.Series) -> pd.Series:
    values = series.astype(float)
    if values.max() == values.min():
        return pd.Series([50.0] * len(values), index=values.index)
    return _scale_0_100(values)


def _scale_0_100(series: pd.Series) -> pd.Series:
    values = series.astype(float).fillna(0.0)
    min_value = float(values.min()) if len(values) else 0.0
    max_value = float(values.max()) if len(values) else 0.0
    if math.isclose(min_value, max_value):
        return pd.Series([50.0 if max_value > 0 else 0.0] * len(values), index=values.index)
    return ((values - min_value) / (max_value - min_value)) * 100.0
