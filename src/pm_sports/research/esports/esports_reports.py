"""Shared esports report persistence helpers."""

from __future__ import annotations

import csv
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.research.provider_real_lifecycle import safety_flags


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def esports_reports_dir(data_dir: str | Path) -> Path:
    path = Path(data_dir) / "reports" / "esports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def esports_processed_dir(data_dir: str | Path, name: str = "esports") -> Path:
    path = Path(data_dir) / "processed" / "esports" / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def esports_raw_dir(data_dir: str | Path, name: str = "esports") -> Path:
    path = Path(data_dir) / "raw" / "esports" / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_csv(path: str | Path, rows: list[dict[str, Any]], columns: list[str] | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = columns or list(dict.fromkeys(key for row in rows for key in row.keys())) or ["empty"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, sort_keys=True, default=str) if isinstance(value, (dict, list)) else value for key, value in row.items()})
    return path


def write_json(path: str | Path, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    return path


def write_jsonl(path: str | Path, rows: list[dict[str, Any]]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
    return path


def markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:120].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def write_report_bundle(
    *,
    prefix: str,
    rows: list[dict[str, Any]],
    markdown: str,
    raw_payload: Any | None,
    config: EffectiveConfig,
    parameters: dict[str, Any],
    metrics: dict[str, Any],
    processed_latest_name: str | None = None,
) -> dict[str, Path]:
    data_dir = config.resolved_data_dir()
    stamp = utc_stamp()
    reports = esports_reports_dir(data_dir)
    processed = esports_processed_dir(data_dir)
    raw_dir = esports_raw_dir(data_dir)
    csv_path = reports / f"{prefix}_{stamp}.csv"
    md_path = reports / f"{prefix}_{stamp}.md"
    meta_path = reports / f"{prefix}_{stamp}.meta.json"
    write_csv(csv_path, rows)
    md_path.write_text(markdown, encoding="utf-8")
    paths: dict[str, Path] = {"csv": csv_path, "md": md_path, "meta": meta_path}
    if processed_latest_name:
        latest = processed / processed_latest_name
        write_csv(latest, rows)
        paths["latest_csv"] = latest
    if raw_payload is not None:
        raw_json = raw_dir / f"{prefix}_{stamp}.json"
        write_json(raw_json, raw_payload)
        paths["raw_json"] = raw_json
    run_meta = safe_run_meta(config, command=prefix, parameters=parameters, metrics=metrics)
    meta_path.write_text(json.dumps({**run_meta, "paths": {k: str(v) for k, v in paths.items()}}, indent=2, sort_keys=True, default=str), encoding="utf-8")
    for key, path in list(paths.items()):
        if path.suffix in {".csv", ".md", ".json"} and key != "meta":
            paths[f"{key}_meta"] = write_artifact_metadata(path, row_count=len(rows), run_meta=run_meta)
    return paths


def safe_run_meta(config: EffectiveConfig, *, command: str, parameters: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    safe_params = sanitize(parameters)
    return {
        "generated_at": utc_iso(),
        "config_hash": config.config_hash,
        "effective_config": config.to_dict(),
        "command": command,
        "parameters": safe_params,
        "metrics": metrics,
        "universe_profile": "esports",
        "filters_applied": {"esports_only": True, "research_only": True},
        "source_endpoints": list(parameters.get("source_endpoints") or []),
        "safety_flags": safety_flags(config),
    }


def sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            low = str(key).lower()
            if any(secret in low for secret in ("api_key", "apikey", "authorization", "bearer", "secret", "private", "wallet")):
                continue
            out[key] = sanitize(item)
        return out
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    text = str(value)
    if "Bearer " in text or "apiKey=" in text or "THE_ODDS_API_KEY" in text:
        return "[REDACTED]"
    return value


def copy_latest(src: Path, latest: Path) -> Path:
    latest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, latest)
    return latest
