"""Presentation helpers for the local smart-wallet Streamlit dashboard."""

from __future__ import annotations

import html
import json
import math
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from numbers import Integral, Real
from typing import Any

import pandas as pd
from pandas.api.types import (
    is_bool_dtype,
    is_datetime64_any_dtype,
    is_numeric_dtype,
    is_object_dtype,
    is_string_dtype,
    is_timedelta64_dtype,
)

CSS_STYLE = """
<style>
:root {
  --sw-bg: #0B1020;
  --sw-surface: #111827;
  --sw-elevated: #172033;
  --sw-border: #263244;
  --sw-muted: #9CA3AF;
  --sw-text: #E5E7EB;
  --sw-soft: #1F2937;
  --sw-purple: #7C3AED;
  --sw-blue: #38BDF8;
  --sw-green: #34D399;
  --sw-amber: #FBBF24;
  --sw-red: #F87171;
}
.stApp { background: radial-gradient(circle at top left, rgba(124,58,237,0.20), transparent 32rem), var(--sw-bg); color: var(--sw-text); }
.block-container { padding-top: 1.5rem; padding-bottom: 3rem; max-width: 1400px; }
[data-testid="stSidebar"] { background: #070B16; border-right: 1px solid var(--sw-border); }
[data-testid="stSidebar"] * { color: var(--sw-text); }
div[data-testid="stMetricValue"] { color: var(--sw-text); }
h1, h2, h3, h4, h5, h6, p, li, label, span { color: var(--sw-text); }
.stTabs [data-baseweb="tab-list"] { gap: 8px; }
.stTabs [data-baseweb="tab"] {
  background: rgba(17,24,39,0.82);
  border: 1px solid var(--sw-border);
  border-radius: 999px;
  padding: 8px 14px;
}
.stTabs [aria-selected="true"] {
  background: linear-gradient(135deg, rgba(124,58,237,0.95), rgba(56,189,248,0.55));
  border-color: rgba(124,58,237,0.95);
}
.sw-hero {
  border: 1px solid var(--sw-border);
  background: linear-gradient(135deg, rgba(17,24,39,0.96) 0%, rgba(23,32,51,0.95) 58%, rgba(49,46,129,0.82) 100%);
  border-radius: 24px;
  padding: 24px 28px;
  margin-bottom: 18px;
  box-shadow: 0 22px 55px rgba(0, 0, 0, 0.24);
}
.sw-hero h1 { margin: 0 0 8px 0; font-size: 2.2rem; letter-spacing: -0.055em; color: #F9FAFB; }
.sw-hero p { margin: 0; color: #CBD5E1; max-width: 1060px; line-height: 1.55; }
.sw-gate-panel {
  border: 1px solid rgba(251,191,36,0.42);
  background: linear-gradient(135deg, rgba(251,191,36,0.11), rgba(124,58,237,0.13) 52%, rgba(23,32,51,0.95));
  border-radius: 22px;
  padding: 18px 20px;
  margin: 10px 0 16px 0;
  box-shadow: 0 18px 42px rgba(0,0,0,0.22);
}
.sw-gate-panel .eyebrow { color: var(--sw-muted); font-size: 0.76rem; font-weight: 750; letter-spacing: 0.12em; text-transform: uppercase; }
.sw-gate-panel .gate-value { color: #F9FAFB; font-size: 2.45rem; font-weight: 850; letter-spacing: -0.065em; line-height: 1; margin-top: 7px; }
.sw-gate-panel .summary { color: #CBD5E1; margin-top: 9px; max-width: 1000px; line-height: 1.45; }
.sw-badge-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 13px; }
.sw-card {
  border: 1px solid var(--sw-border);
  background: var(--sw-surface);
  border-radius: 20px;
  padding: 16px 17px;
  min-height: 118px;
  box-shadow: 0 15px 34px rgba(0, 0, 0, 0.18);
}
.sw-card .label { color: var(--sw-muted); font-size: 0.78rem; font-weight: 650; text-transform: uppercase; letter-spacing: 0.08em; }
.sw-card .value { color: var(--sw-text); font-size: 1.72rem; font-weight: 760; letter-spacing: -0.04em; margin-top: 7px; }
.sw-card .caption { color: var(--sw-muted); font-size: 0.86rem; margin-top: 7px; line-height: 1.35; }
.sw-callout {
  border: 1px solid rgba(251,191,36,0.38);
  background: rgba(251,191,36,0.10);
  border-radius: 16px;
  padding: 13px 15px;
  color: #FDE68A;
  margin: 10px 0 16px 0;
}
.sw-note {
  border: 1px solid var(--sw-border);
  background: rgba(17,24,39,0.86);
  border-radius: 16px;
  padding: 13px 15px;
  color: #CBD5E1;
  margin: 10px 0 16px 0;
}
.sw-action {
  border: 1px solid rgba(124,58,237,0.58);
  background: linear-gradient(135deg, rgba(124,58,237,0.20), rgba(56,189,248,0.10));
  border-radius: 18px;
  padding: 15px 17px;
  margin: 10px 0 18px 0;
  color: #F9FAFB;
}
.sw-action strong { color: #F9FAFB; }
.sw-action code {
  background: rgba(124,58,237,0.25);
  border: 1px solid rgba(124,58,237,0.38);
  border-radius: 8px;
  padding: 2px 6px;
  color: #EDE9FE;
}
.sw-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 0.78rem;
  font-weight: 700;
  border: 1px solid transparent;
  white-space: nowrap;
}
.sw-badge-success { color: #A7F3D0; background: rgba(52,211,153,0.12); border-color: rgba(52,211,153,0.38); }
.sw-badge-warning { color: #FDE68A; background: rgba(251,191,36,0.12); border-color: rgba(251,191,36,0.38); }
.sw-badge-danger { color: #FECACA; background: rgba(248,113,113,0.12); border-color: rgba(248,113,113,0.38); }
.sw-badge-info { color: #BAE6FD; background: rgba(56,189,248,0.12); border-color: rgba(56,189,248,0.38); }
.sw-badge-neutral { color: #CBD5E1; background: rgba(156,163,175,0.10); border-color: rgba(156,163,175,0.26); }
.small-muted { color: var(--sw-muted); font-size: 0.86rem; }
hr { border-color: var(--sw-border); }
[data-testid="stDataFrame"] {
  border: 1px solid var(--sw-border);
  border-radius: 16px;
  overflow: hidden;
}
</style>
"""

_IDENTIFIER_COLUMNS = {
    "asset",
    "asset_id",
    "token",
    "token_id",
    "condition_id",
    "proxy_wallet",
    "transaction_hash",
    "market",
    "outcome",
    "match_status",
    "warning",
    "warnings",
    "horizons_seconds",
    "horizon_seconds",
}


def format_number(value: Any, decimals: int = 2, compact: bool = True, prefix: str = "") -> str:
    """Format dashboard numbers defensively."""
    number = _to_float(value)
    if number is None:
        return "—"
    sign = "-" if number < 0 else ""
    absolute = abs(number)
    if compact:
        for threshold, suffix in [(1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")]:
            if absolute >= threshold:
                return f"{sign}{prefix}{absolute / threshold:.{decimals}f}{suffix}"
    if float(number).is_integer():
        return f"{prefix}{number:,.0f}"
    return f"{prefix}{number:,.{decimals}f}"


def format_int(value: Any) -> str:
    """Format an integer with thousands separators."""
    number = _to_float(value)
    if number is None:
        return "—"
    return f"{number:,.0f}"


def format_float(value: Any, digits: int = 2) -> str:
    """Format a float with thousands separators."""
    number = _to_float(value)
    if number is None:
        return "—"
    return f"{number:,.{digits}f}"


def format_money(value: Any, digits: int = 2) -> str:
    """Format a currency value with consistent negative placement."""
    number = _to_float(value)
    if number is None:
        return "—"
    sign = "-" if number < 0 else ""
    return f"{sign}${abs(number):,.{digits}f}"


def format_pct(value: Any, digits: int = 1, decimals: int | None = None) -> str:
    """Format a ratio as a percentage."""
    if decimals is not None:
        digits = decimals
    number = _to_float(value)
    if number is None:
        return "—"
    return f"{number * 100:.{digits}f}%"


def short_addr(value: Any, prefix: int = 6, suffix: int = 4) -> str:
    """Shorten wallet/condition identifiers without implying identity."""
    text = str(value or "").strip()
    if not text:
        return "—"
    if len(text) <= prefix + suffix + 1:
        return text
    return f"{text[:prefix]}…{text[-suffix:]}"


def status_badge(label: str, variant: str = "neutral") -> str:
    """Return an HTML badge for Streamlit markdown."""
    clean_variant = variant if variant in {"success", "warning", "danger", "info", "neutral"} else "neutral"
    return f'<span class="sw-badge sw-badge-{clean_variant}">{html.escape(str(label))}</span>'


def metric_card(st_module: Any, title: str, value: Any, caption: str = "", *, badge: str = "", variant: str = "neutral") -> None:
    """Render a compact metric card using the provided Streamlit module."""
    badge_html = status_badge(badge, variant) if badge else ""
    st_module.markdown(
        "\n".join(
            [
                '<div class="sw-card">',
                f'<div class="label">{html.escape(title)}</div>',
                f'<div class="value">{html.escape(str(value))}</div>',
                f'<div style="margin-top: 8px;">{badge_html}</div>' if badge_html else "",
                f'<div class="caption">{html.escape(caption)}</div>' if caption else "",
                "</div>",
            ]
        ),
        unsafe_allow_html=True,
    )


def prepare_dataframe_for_streamlit(df: pd.DataFrame | None) -> pd.DataFrame:
    """Return an Arrow-safe copy suitable for ``st.dataframe``.

    Streamlit serializes dataframes through PyArrow. Huge token identifiers,
    mixed object columns, nested payloads, timezone objects, Decimals, NaN, and
    infinities can break that path. This function keeps useful numeric columns
    numeric where practical, but normalizes known identifiers and mixed objects
    into stable display strings so one table cannot crash the whole dashboard.
    """
    if df is None or df.empty:
        return pd.DataFrame()

    prepared = df.copy(deep=True)
    prepared.columns = _simple_column_names(prepared.columns)

    for column in list(prepared.columns):
        series = prepared[column]
        normalized_name = _normalize_column_name(column)

        if normalized_name in _IDENTIFIER_COLUMNS:
            prepared[column] = series.map(_identifier_to_string).astype(object)
            continue

        if is_datetime64_any_dtype(series) or is_timedelta64_dtype(series):
            prepared[column] = series.map(_datetime_to_iso_or_empty).astype(object)
            continue

        if is_bool_dtype(series):
            prepared[column] = series.astype(object).map(_safe_bool_or_none)
            continue

        if is_numeric_dtype(series):
            prepared[column] = _clean_numeric_series(series)
            continue

        if is_object_dtype(series) or is_string_dtype(series):
            prepared[column] = _clean_object_series(series)
            continue

        prepared[column] = series.astype(object).map(_display_scalar)

    return prepared


def dataframe_render_kwargs(
    *,
    height: int | str | None = None,
    column_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build kwargs for ``st.dataframe`` without passing explicit null values."""
    kwargs: dict[str, Any] = {"use_container_width": True, "hide_index": True}
    if height is not None:
        kwargs["height"] = height
    if column_config is not None:
        kwargs["column_config"] = column_config
    return kwargs


def safe_dataframe(
    df: pd.DataFrame | None,
    title: str | None = None,
    height: int | None = None,
    column_config: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Render a dataframe through Streamlit without letting Arrow failures crash.

    Returns the prepared frame to keep the helper easy to smoke-test manually.
    """
    import streamlit as st

    prepared = prepare_dataframe_for_streamlit(df)
    label = title or "Table"
    if prepared.empty:
        st.info(f"{label}: no rows available.")
        return prepared

    if title:
        st.caption(title)

    try:
        st.dataframe(prepared, **dataframe_render_kwargs(height=height, column_config=column_config))
    except Exception as exc:  # pragma: no cover - requires Streamlit/PyArrow runtime
        st.warning(
            f"{label} hit a typed dataframe rendering issue ({type(exc).__name__}). "
            "Showing a string-safe fallback so the dashboard can continue."
        )
        fallback = prepared.astype(str)
        st.dataframe(fallback, **dataframe_render_kwargs(height=height))
    return prepared


def _to_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return None
        return number
    except (TypeError, ValueError):
        return None


def _simple_column_names(columns: pd.Index) -> list[str]:
    output: list[str] = []
    seen: dict[str, int] = {}
    for index, column in enumerate(columns):
        if isinstance(column, tuple):
            base = "_".join(str(part).strip() for part in column if str(part).strip())
        else:
            base = str(column).strip()
        if not base:
            base = f"column_{index + 1}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        output.append(base if count == 0 else f"{base}_{count + 1}")
    return output


def _normalize_column_name(column: str) -> str:
    return str(column).strip().lower()


def _clean_numeric_series(series: pd.Series) -> pd.Series:
    cleaned = pd.to_numeric(series, errors="coerce")
    cleaned = cleaned.astype(object)
    return cleaned.map(lambda value: None if _is_missing_or_nonfinite(value) else value)


def _clean_object_series(series: pd.Series) -> pd.Series:
    non_missing = [value for value in series.tolist() if not _is_missing_or_nonfinite(value)]
    if not non_missing:
        return pd.Series([""] * len(series), index=series.index, dtype=object)

    if any(_is_complex_value(value) for value in non_missing):
        return series.map(lambda value: "" if _is_missing_or_nonfinite(value) else _json_or_string(value)).astype(object)

    if any(isinstance(value, (datetime, date, time, pd.Timestamp)) for value in non_missing):
        return series.map(_datetime_to_iso_or_empty).astype(object)

    type_names = {_display_type_name(value) for value in non_missing}
    has_huge_int = any(isinstance(value, Integral) and not isinstance(value, bool) and _is_outside_arrow_int64(value) for value in non_missing)

    if type_names <= {"str"}:
        return series.map(lambda value: "" if _is_missing_or_nonfinite(value) else str(value)).astype(object)

    if type_names <= {"decimal"}:
        converted = series.map(_decimal_to_float_or_string).astype(object)
        return converted.map(lambda value: None if _is_missing_or_nonfinite(value) else value)

    if has_huge_int or len(type_names) > 1 or "str" in type_names:
        return series.map(lambda value: "" if _is_missing_or_nonfinite(value) else _json_or_string(value)).astype(object)

    return series.map(_display_scalar).astype(object)


def _display_scalar(value: Any) -> Any:
    if _is_missing_or_nonfinite(value):
        return None
    if _is_complex_value(value):
        return _json_or_string(value)
    if isinstance(value, Decimal):
        return _decimal_to_float_or_string(value)
    if isinstance(value, (datetime, date, time, pd.Timestamp)):
        return _datetime_to_iso_or_empty(value)
    if isinstance(value, Integral) and not isinstance(value, bool) and _is_outside_arrow_int64(value):
        return str(value)
    return value


def _identifier_to_string(value: Any) -> str:
    if _is_missing_or_nonfinite(value):
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Integral) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return str(value)
        if number.is_integer():
            return str(int(number))
    return str(value)


def _json_or_string(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (datetime, date, time, pd.Timestamp)):
        return _datetime_to_iso_or_empty(value)
    if isinstance(value, (dict, list, tuple, set)):
        if isinstance(value, set):
            value = sorted(value, key=lambda item: str(item))
        try:
            return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _datetime_to_iso_or_empty(value: Any) -> str:
    if _is_missing_or_nonfinite(value):
        return ""
    if isinstance(value, pd.Timedelta):
        return str(value)
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    try:
        timestamp = pd.to_datetime(value, errors="coerce", utc=True)
    except (TypeError, ValueError):
        return str(value)
    if pd.isna(timestamp):
        return ""
    return timestamp.isoformat()


def _decimal_to_float_or_string(value: Any) -> float | str | None:
    if _is_missing_or_nonfinite(value):
        return None
    if not isinstance(value, Decimal):
        return value
    try:
        if not value.is_finite():
            return None
        number = float(value)
        if math.isfinite(number):
            return number
    except (InvalidOperation, OverflowError, ValueError):
        pass
    return format(value, "f")


def _safe_bool_or_none(value: Any) -> bool | None:
    if _is_missing_or_nonfinite(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    return None


def _is_complex_value(value: Any) -> bool:
    return isinstance(value, (dict, list, tuple, set))


def _display_type_name(value: Any) -> str:
    if isinstance(value, str):
        return "str"
    if isinstance(value, Decimal):
        return "decimal"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, Integral):
        return "int"
    if isinstance(value, Real):
        return "float"
    return type(value).__name__


def _is_outside_arrow_int64(value: Any) -> bool:
    try:
        integer = int(value)
    except (TypeError, ValueError):
        return False
    return integer > 9_223_372_036_854_775_807 or integer < -9_223_372_036_854_775_808


def _is_missing_or_nonfinite(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, Decimal):
        return not value.is_finite()
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            return math.isnan(float(value)) or math.isinf(float(value))
        except (TypeError, ValueError, OverflowError):
            return False
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False
