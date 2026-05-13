"""Small loading helpers for scripts and notebooks."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.schemas import EXTERNAL_ODDS_COLUMN_ALIASES, REQUIRED_EXTERNAL_ODDS_COLUMNS
from pm_sports.data.football_market_parsing import external_subtype_for_provider_market
from pm_sports.math.odds_math import devig_external_odds_rows, normalize_external_market_type
from pm_sports.storage import Storage


def load_markets(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    return Storage(data_dir).load_markets()


def load_orderbooks(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    return Storage(data_dir).load_orderbooks()


def load_trades(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    return Storage(data_dir).load_trades()


def load_external_odds_csv(path: str | Path) -> list[dict[str, Any]]:
    """Load and de-vig an external odds CSV using the required local schema."""
    csv_path = Path(path)
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = set(reader.fieldnames or [])
        effective_fieldnames = set(fieldnames)
        for alias, canonical in EXTERNAL_ODDS_COLUMN_ALIASES.items():
            if alias in fieldnames:
                effective_fieldnames.add(canonical)
        missing = REQUIRED_EXTERNAL_ODDS_COLUMNS - effective_fieldnames
        if missing:
            raise ValueError(f"external odds CSV missing required columns: {', '.join(sorted(missing))}")
        rows = [_normalize_external_odds_row(row) for row in reader]
    return devig_external_odds_rows(rows)


def save_external_odds_rows(
    rows: list[dict[str, Any]],
    data_dir: str | Path,
    config: EffectiveConfig,
    *,
    source_csv: str | Path,
    command: str = "load-odds-csv",
    parameters: dict[str, Any] | None = None,
) -> dict[str, Path]:
    data_dir = Path(data_dir)
    processed_dir = data_dir / "processed" / "external_odds"
    processed_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    csv_path = processed_dir / f"external_odds_{stamp}.csv"
    latest_csv = processed_dir / "latest.csv"
    write_rows_csv(csv_path, rows)
    write_rows_csv(latest_csv, rows)
    run_meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "source_endpoints": [f"local CSV: {source_csv}"],
        "command": command,
        "parameters": parameters or {"odds_csv": str(source_csv)},
        "errors": [row for row in rows if row.get("warning")],
    }
    csv_meta = write_artifact_metadata(csv_path, row_count=len(rows), run_meta=run_meta)
    latest_csv_meta = write_artifact_metadata(latest_csv, row_count=len(rows), run_meta=run_meta)
    return {"csv": csv_path, "latest_csv": latest_csv, "csv_meta": csv_meta, "latest_csv_meta": latest_csv_meta}


def load_latest_external_odds(data_dir: str | Path = "data") -> list[dict[str, Any]]:
    path = Path(data_dir) / "processed" / "external_odds" / "latest.csv"
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [_coerce_csv_row(row) for row in csv.DictReader(handle)]


def _normalize_external_odds_row(row: dict[str, Any]) -> dict[str, Any]:
    normalized = {key: (value.strip() if isinstance(value, str) else value) for key, value in row.items()}
    for alias, canonical in EXTERNAL_ODDS_COLUMN_ALIASES.items():
        if not normalized.get(canonical) and normalized.get(alias):
            normalized[canonical] = normalized.get(alias)
    normalized["external_market_type"] = str(normalized.get("external_market_type") or normalized.get("market_type") or "").strip()
    normalized["external_outcome"] = str(normalized.get("external_outcome") or normalized.get("outcome") or "").strip()
    normalized["sport"] = str(normalized.get("sport", "")).strip().lower()
    normalized["league"] = str(normalized.get("league", "")).strip()
    normalized["market_type"] = normalize_external_market_type(str(normalized.get("market_type", "")))
    normalized["bookmaker"] = str(normalized.get("bookmaker", "")).strip()
    normalized["outcome"] = str(normalized.get("outcome", "")).strip()
    normalized["event_id_external"] = str(normalized.get("event_id_external") or "").strip()
    normalized["source"] = str(normalized.get("source") or "csv").strip()
    normalized["provider"] = str(normalized.get("provider") or normalized.get("source") or "").strip()
    normalized["provider_event_id"] = str(normalized.get("provider_event_id") or normalized.get("event_id_external") or "").strip()
    normalized["bookmaker_key"] = str(normalized.get("bookmaker_key") or normalized.get("bookmaker") or "").strip()
    normalized["provider_market_key"] = str(normalized.get("provider_market_key") or normalized.get("market_type") or "").strip()
    subtype = external_subtype_for_provider_market(str(normalized.get("provider_market_key") or ""), str(normalized.get("market_type") or ""))
    normalized["external_market_subtype"] = str(normalized.get("external_market_subtype") or subtype.market_subtype).strip()
    normalized["external_period"] = str(normalized.get("external_period") or normalized.get("period") or subtype.period).strip()
    if normalized.get("external_supported_for_pm_matching") in (None, ""):
        normalized["external_supported_for_pm_matching"] = subtype.is_supported_for_external_fair_value
    normalized["is_live"] = _parse_bool(normalized.get("is_live"))
    normalized["period"] = str(normalized.get("period") or "").strip()
    normalized["line"] = str(normalized.get("line") or "").strip()
    normalized["handicap"] = str(normalized.get("handicap") or "").strip()
    normalized["raw_json"] = str(normalized.get("raw_json") or "").strip()
    try:
        normalized["decimal_odds"] = float(normalized.get("decimal_odds", ""))
    except (TypeError, ValueError):
        normalized["decimal_odds"] = normalized.get("decimal_odds", "")
    return normalized


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def write_rows_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = sorted({key for row in rows for key in row})
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_value(value) for key, value in row.items()})


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _coerce_csv_row(row: dict[str, Any]) -> dict[str, Any]:
    coerced = dict(row)
    for key in ("decimal_odds", "implied_prob_raw", "implied_prob_devigged", "overround"):
        if coerced.get(key) in (None, ""):
            coerced[key] = None
            continue
        try:
            coerced[key] = float(coerced[key])
        except (TypeError, ValueError):
            pass
    coerced["valid_market_group"] = _parse_bool(coerced.get("valid_market_group"))
    coerced["is_live"] = _parse_bool(coerced.get("is_live"))
    return coerced


__all__ = [
    "load_external_odds_csv",
    "load_latest_external_odds",
    "load_markets",
    "load_orderbooks",
    "load_trades",
    "save_external_odds_rows",
    "write_rows_csv",
]
