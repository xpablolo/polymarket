"""Report writers for near-certain research scans."""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata

REPORT_COLUMNS = [
    "question", "outcome", "market_id", "token_id", "category", "tags", "end_time", "hours_to_expiry",
    "best_ask", "best_bid", "spread", "depth_top", "volume_24h", "liquidity", "gross_return_if_correct",
    "estimated_fee", "estimated_fee_per_share", "estimated_slippage_per_share", "net_return_if_correct", "net_return_per_day",
    "net_return_bps", "confidence_score", "resolution_risk_score", "recommendation", "risk_flags",
    "resolution_source_detected", "wording_risk_flags", "filter_reason", "rejection_reason", "cache_status",
    "fee_rate_used", "fee_model_used", "fee_rate_source", "max_fill_notional_estimate", "slug", "event_id", "market_id",
]


def write_near_certain_reports(*, rows: list[dict[str, Any]], rejected_rows: list[dict[str, Any]], meta: dict[str, Any], config: EffectiveConfig, data_dir: Path) -> dict[str, Path]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = data_dir / "reports" / "near_certain"
    report_dir.mkdir(parents=True, exist_ok=True)
    csv_path = report_dir / f"near_certain_scan_{stamp}.csv"
    md_path = report_dir / f"near_certain_scan_{stamp}.md"
    meta_path = report_dir / f"near_certain_scan_{stamp}.meta.json"
    latest_csv = report_dir / "near_certain_scan_latest.csv"
    latest_md = report_dir / "near_certain_scan_latest.md"
    latest_meta = report_dir / "near_certain_scan_latest.meta.json"

    _write_csv(csv_path, rows)
    md_path.write_text(render_markdown(rows, rejected_rows, meta), encoding="utf-8")
    safe_meta = _safe_meta(meta, rows, rejected_rows, config)
    meta_path.write_text(json.dumps(safe_meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    shutil.copyfile(csv_path, latest_csv)
    shutil.copyfile(md_path, latest_md)
    shutil.copyfile(meta_path, latest_meta)
    for artifact in (csv_path, latest_csv):
        write_artifact_metadata(artifact, row_count=len(rows), run_meta=safe_meta)
    return {"csv": csv_path, "md": md_path, "meta_json": meta_path, "latest_csv": latest_csv, "latest_md": latest_md, "latest_meta_json": latest_meta}


def render_markdown(rows: list[dict[str, Any]], rejected_rows: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    rec_counts = Counter(str(r.get("recommendation") or "") for r in rows)
    rejection_counts = Counter(str(r.get("rejection_reason") or r.get("filter_reason") or "") for r in rejected_rows)
    top = sorted(rows, key=lambda r: (float(r.get("confidence_score") or 0), float(r.get("net_return_if_correct") or 0)), reverse=True)[:20]
    return "\n".join([
        "# Near-certain / near-resolution scan (research-only)",
        "",
        "## Summary",
        *[f"- **{k}**: {v}" for k, v in meta.get("metrics", {}).items()],
        "",
        "## Recommendation counts",
        *(([f"- **{k or 'EMPTY'}**: {v}" for k, v in sorted(rec_counts.items())]) or ["- None"]),
        "",
        "## Top opportunities",
        _markdown_table(top[:10], ["question", "outcome", "best_ask", "net_return_if_correct", "net_return_per_day", "hours_to_expiry", "confidence_score", "resolution_risk_score", "recommendation", "risk_flags"]),
        "",
        "## Candidate table",
        _markdown_table(rows[:50], ["question", "outcome", "market_id", "token_id", "category", "end_time", "best_ask", "depth_top", "net_return_if_correct", "confidence_score", "recommendation"]),
        "",
        "## Rejection reasons",
        *(([f"- **{k}**: {v}" for k, v in sorted(rejection_counts.items())]) or ["- None"]),
        "",
        "## Safety",
        "- Research-only output; HIGH_CONFIDENCE_RESEARCH is not a trade signal.",
        "- Public Gamma/CLOB read-only data only.",
        "- No trading, orders, wallet/private keys, auth endpoints, signing, user websocket, broker, paper execution, Telegram, or external alerts.",
    ])


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    columns = list(dict.fromkeys(REPORT_COLUMNS + sorted({k for r in rows for k in r.keys()})))
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _safe_meta(meta: dict[str, Any], rows: list[dict[str, Any]], rejected_rows: list[dict[str, Any]], config: EffectiveConfig) -> dict[str, Any]:
    payload = dict(meta)
    payload["generated_at"] = datetime.now(timezone.utc).isoformat()
    payload["config_hash"] = config.config_hash
    payload["effective_config"] = config.to_dict()
    payload["rows"] = len(rows)
    payload["rejected_rows"] = len(rejected_rows)
    payload["safety"] = "research-only public read-only data; no credential material/auth/trading"
    # Defense-in-depth: do not include environment or keys.
    payload.pop("env", None)
    payload.pop("headers", None)
    return payload


def _markdown_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_None_"
    header = "| " + " | ".join(columns) + " |"
    sep = "| " + " | ".join(["---"] * len(columns)) + " |"
    body = []
    for row in rows:
        cells = []
        for col in columns:
            value = row.get(col, "")
            if isinstance(value, float):
                value = f"{value:.6g}"
            text = str(value).replace("|", "\\|").replace("\n", " ")
            cells.append(text[:140])
        body.append("| " + " | ".join(cells) + " |")
    return "\n".join([header, sep, *body])
