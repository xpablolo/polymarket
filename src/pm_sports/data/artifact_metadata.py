"""Artifact sidecar metadata helpers for reproducible data runs."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


def artifact_metadata_path(path: str | Path) -> Path:
    """Return the sidecar path for a generated artifact.

    Example: ``market_universe.csv`` -> ``market_universe.csv.meta.json``.
    """
    artifact_path = Path(path)
    return artifact_path.with_name(f"{artifact_path.name}.meta.json")


def write_artifact_metadata(path: str | Path, *, row_count: int, run_meta: Mapping[str, Any]) -> Path:
    """Write a reproducibility sidecar for one generated CSV/JSONL artifact."""
    artifact_path = Path(path)
    effective_config = dict(run_meta.get("effective_config") or {})
    payload = {
        "artifact_path": str(artifact_path),
        "created_at": str(run_meta.get("downloaded_at") or run_meta.get("generated_at") or utc_iso()),
        "config_hash": run_meta.get("config_hash") or effective_config.get("config_hash"),
        "effective_config": effective_config,
        "paper_mode": bool(effective_config.get("paper_mode", True)),
        "live_trading_enabled": bool(effective_config.get("live_trading_enabled", False)),
        "source_endpoints": list(run_meta.get("source_endpoints") or []),
        "row_count": int(row_count),
        "errors_count": errors_count(run_meta),
        "command": run_meta.get("command", "unknown"),
        "parameters": dict(run_meta.get("parameters") or run_meta.get("effective_parameters") or {}),
        "universe_profile": run_meta.get("universe_profile"),
        "filters_applied": dict(run_meta.get("filters_applied") or {}),
        "git_commit": git_commit_or_none(artifact_path),
    }
    sidecar = artifact_metadata_path(artifact_path)
    sidecar.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    return sidecar


def errors_count(run_meta: Mapping[str, Any]) -> int:
    errors = run_meta.get("errors")
    if isinstance(errors, list):
        return len(errors)
    errors_by_type = run_meta.get("errors_by_type")
    if isinstance(errors_by_type, Mapping):
        return sum(int(value) for value in errors_by_type.values())
    return 0


def git_commit_or_none(path: str | Path) -> str | None:
    """Best-effort git SHA lookup. Never fails collection if not in a repo."""
    try:
        cwd = Path(path).resolve().parent
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.0,
        )
    except Exception:
        return None
    commit = completed.stdout.strip()
    return commit or None


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
