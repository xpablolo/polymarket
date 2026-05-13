"""Report writers for smart-wallet research-only datasets."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, fields, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.research.smart_wallets.schemas import (
    MarketPosition,
    TradeMarkout,
    WalletMarkoutSummary,
    WalletProfile,
    WalletTrade,
)


def write_smart_wallet_report(
    condition_id: str,
    positions: list[MarketPosition],
    trades: list[WalletTrade],
    profiles: list[WalletProfile],
    output_dir: str | Path,
    metadata: dict[str, Any] | None = None,
) -> Path:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    positions_path = output / "smart_wallet_positions.csv"
    trades_path = output / "smart_wallet_trades.csv"
    profiles_path = output / "smart_wallet_profiles.csv"
    metadata_path = output / "smart_wallet_collection_metadata.json"
    report_path = output / "smart_wallet_report.md"

    metadata = _collection_metadata(condition_id, positions, trades, profiles, metadata)
    _write_dataclass_csv(positions_path, positions, MarketPosition)
    _write_dataclass_csv(trades_path, trades, WalletTrade)
    _write_dataclass_csv(profiles_path, profiles, WalletProfile)
    metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True, default=str), encoding="utf-8")
    report_path.write_text(_render_markdown(condition_id, positions, trades, profiles, metadata), encoding="utf-8")
    return report_path


def write_smart_wallet_markout_report(
    condition_id: str,
    trades: list[WalletTrade],
    markouts: list[TradeMarkout],
    summaries: list[WalletMarkoutSummary],
    output_dir: str | Path,
    *,
    input_dir: str | Path | None = None,
    price_source: str | Path = "auto",
    horizons_seconds: list[int] | tuple[int, ...] = (60, 300, 900, 3600),
    max_snapshot_lag_seconds: int | float = 120,
    price_metadata: dict[str, Any] | None = None,
) -> Path:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    trade_markouts_path = output / "smart_wallet_trade_markouts.csv"
    summary_path = output / "smart_wallet_markout_summary.csv"
    report_path = output / "smart_wallet_markout_report.md"

    _write_dataclass_csv(trade_markouts_path, markouts, TradeMarkout)
    _write_dataclass_csv(summary_path, summaries, WalletMarkoutSummary)
    report_path.write_text(
        _render_markout_markdown(
            condition_id=condition_id,
            trades=trades,
            markouts=markouts,
            summaries=summaries,
            input_dir=input_dir,
            price_source=price_source,
            horizons_seconds=list(horizons_seconds),
            max_snapshot_lag_seconds=max_snapshot_lag_seconds,
            price_metadata=price_metadata or {},
        ),
        encoding="utf-8",
    )
    return report_path


def enrich_profiles_with_markouts(input_dir: str | Path, summaries: list[WalletMarkoutSummary]) -> Path | None:
    """Add markout columns to an existing smart_wallet_profiles.csv without removing fields."""
    profiles_path = Path(input_dir) / "smart_wallet_profiles.csv"
    if not profiles_path.exists():
        return None
    with profiles_path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        original_fields = list(reader.fieldnames or [])
    summary_by_key = {(row.proxy_wallet, row.condition_id): row for row in summaries}
    added_fields = ["markout_score_300s", "hit_rate_300s", "vw_markout_300s", "n_marked_trades_300s", "smart_wallet_candidate"]
    fieldnames = list(dict.fromkeys([*original_fields, *added_fields]))
    for row in rows:
        summary = summary_by_key.get((row.get("proxy_wallet", ""), row.get("condition_id", "")))
        if summary is None:
            for field in added_fields:
                row.setdefault(field, "")
            continue
        vw_markout = summary.volume_weighted_markout_300s
        row["markout_score_300s"] = _fmt(summary.markout_score)
        row["hit_rate_300s"] = _fmt(summary.hit_rate_300s)
        row["vw_markout_300s"] = _fmt(vw_markout)
        row["n_marked_trades_300s"] = str(summary.n_marked_trades)
        row["smart_wallet_candidate"] = str(bool(summary.n_marked_trades >= 3 and summary.markout_score > 0 and (vw_markout or 0.0) > 0.0)).lower()
    with profiles_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return profiles_path


def _collection_metadata(condition_id: str, positions: list[MarketPosition], trades: list[WalletTrade], profiles: list[WalletProfile], metadata: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(metadata or {})
    merged.setdefault("condition_id", condition_id)
    merged.setdefault("generated_at", datetime.now(timezone.utc).isoformat())
    merged.setdefault("positions_count", len(positions))
    merged.setdefault("trades_count", len(trades))
    merged.setdefault("profiles_count", len(profiles))
    merged.setdefault("warnings", [])
    merged.setdefault("safety", "research-only public GET data; no auth, signing, orders, cancellations, broker, execution, copy-trading, or paper integration")
    return merged


def _write_dataclass_csv(path: Path, rows: list[Any], schema: type[Any]) -> None:
    columns = [field.name for field in fields(schema)]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(_row_dict(row))


def _row_dict(row: Any) -> dict[str, Any]:
    if is_dataclass(row):
        return asdict(row)
    if isinstance(row, dict):
        return row
    if hasattr(row, "to_dict"):
        return row.to_dict()
    return dict(row)


def _render_markdown(condition_id: str, positions: list[MarketPosition], trades: list[WalletTrade], profiles: list[WalletProfile], metadata: dict[str, Any]) -> str:
    timestamp = datetime.now(timezone.utc).isoformat()
    top_total = sorted(profiles, key=lambda row: row.total_pnl, reverse=True)[:10]
    top_realized = sorted(profiles, key=lambda row: row.realized_pnl, reverse=True)[:10]
    warning_rows = [row for row in profiles if row.sample_warning or row.concentration_warning]
    selected_wallets = metadata.get("selected_proxy_wallets") or []
    warnings = metadata.get("warnings") or []
    return "\n".join(
        [
            f"# Smart wallet market research report: `{condition_id}`",
            "",
            f"Generated at: `{timestamp}`",
            "",
            "## Collection metadata",
            f"- condition_id: `{condition_id}`",
            f"- top_wallets_requested: {metadata.get('top_wallets_requested', '')}",
            f"- top_wallets_effective: {metadata.get('top_wallets_effective', metadata.get('selected_wallets_count', len(selected_wallets)))}",
            f"- selected_wallets: {metadata.get('selected_wallets_count', len(selected_wallets))}",
            f"- pages_fetched: {metadata.get('pages_fetched', '')}",
            f"- capped_by_safety: {metadata.get('capped_by_safety', False)}",
            f"- max_pages_reached: {metadata.get('max_pages_reached', False)}",
            f"- include_trades: {metadata.get('include_trades', bool(trades))}",
            f"- takerOnly: {metadata.get('taker_only', '')}",
            f"- positions_count: {len(positions)}",
            f"- raw_positions_count: {metadata.get('raw_positions_count', len(positions))}",
            f"- trades_count: {len(trades)}",
            f"- profiles_count: {len(profiles)}",
            "",
            "## Data sources",
            "- Public Polymarket Data API GET `/v1/market-positions`.",
            "- Public Polymarket Data API GET `/trades` when trade collection is enabled.",
            "- Research-only artifacts; no authenticated endpoints, wallets, signing, orders, cancellation, broker, execution, live trading, copy-trading, or paper integration.",
            "",
            "## Limitations",
            "- Public API responses can be incomplete, delayed, paginated, or missing wallet trade history.",
            "- Profiles are descriptive behavioral profiles, not proof of automation, identity, or predictive skill.",
            "- PnL fields depend on upstream methodology and should be validated before use in strategy research.",
            "",
            "## Top wallets by total_pnl",
            _profile_table(top_total, ["proxy_wallet", "total_pnl", "realized_pnl", "cash_pnl", "current_value", "n_trades", "outcome"]),
            "",
            "## Top wallets by realized_pnl",
            _profile_table(top_realized, ["proxy_wallet", "realized_pnl", "total_pnl", "gross_volume", "vwap_buy", "vwap_sell", "n_trades"]),
            "",
            "## Behavioral summary",
            f"- Positions parsed: {len(positions)}",
            f"- Trades parsed: {len(trades)}",
            f"- Wallet profiles: {len(profiles)}",
            f"- Profiles with warnings/flags: {len(warning_rows)}",
            "- Use neutral labels: wallet profile, behavioral profile, candidate smart wallet, flow signal.",
            "",
            "## Warnings / flags",
            _profile_table(warning_rows[:25], ["proxy_wallet", "sample_warning", "concentration_warning", "n_trades", "total_pnl", "realized_pnl", "current_value"]),
            "",
            "## Collection warnings",
            *([f"- {warning}" for warning in warnings] or ["- none"]),
            "",
            "## Suggested next research",
            "- Markouts after observed trades and local price snapshots.",
            "- Cross-market consistency of candidate smart wallet behavior.",
            "- Integration with fair value candidates as a research signal, not execution logic.",
            "- Sensitivity checks for low-sample, concentrated, and unrealized-PnL-dominated profiles.",
            "",
        ]
    )


def _render_markout_markdown(
    *,
    condition_id: str,
    trades: list[WalletTrade],
    markouts: list[TradeMarkout],
    summaries: list[WalletMarkoutSummary],
    input_dir: str | Path | None,
    price_source: str | Path,
    horizons_seconds: list[int],
    max_snapshot_lag_seconds: int | float,
    price_metadata: dict[str, Any],
) -> str:
    ok_markouts = [row for row in markouts if row.match_status == "OK"]
    missing_rate = 1.0 - (len(ok_markouts) / len(markouts)) if markouts else 1.0
    top_score = sorted(summaries, key=lambda row: row.markout_score, reverse=True)[:10]
    top_vw = sorted(summaries, key=lambda row: row.volume_weighted_markout_300s if row.volume_weighted_markout_300s is not None else -10**9, reverse=True)[:10]
    top_hit = sorted([row for row in summaries if row.n_marked_trades >= 3 and row.hit_rate_300s is not None], key=lambda row: row.hit_rate_300s or 0.0, reverse=True)[:10]
    negative = sorted([row for row in summaries if (row.volume_weighted_markout_300s or 0.0) < 0], key=lambda row: row.volume_weighted_markout_300s or 0.0)[:10]
    no_snapshots = not price_metadata.get("compatible_snapshots", len(price_metadata.get("files_loaded", [])) if price_metadata else 0)
    return "\n".join(
        [
            f"# Smart wallet markout analysis: `{condition_id}`",
            "",
            f"Generated at: `{datetime.now(timezone.utc).isoformat()}`",
            f"- condition_id: `{condition_id}`",
            f"- source input: `{input_dir or ''}`",
            f"- price source: `{price_source}`",
            f"- horizons_seconds: `{','.join(str(item) for item in horizons_seconds)}`",
            f"- max_snapshot_lag_seconds: {max_snapshot_lag_seconds}",
            f"- trades: {len(trades)}",
            f"- markout rows: {len(markouts)}",
            f"- OK markouts: {len(ok_markouts)}",
            f"- missing_rate: {_fmt(missing_rate)}",
            "",
            "## Price source metadata",
            *([f"- {key}: `{_fmt(value)}`" for key, value in sorted(price_metadata.items()) if key not in {"warnings"}] or ["- none"]),
            *([f"- warning: {warning}" for warning in price_metadata.get("warnings", [])] if isinstance(price_metadata.get("warnings"), list) else []),
            *(["", "No compatible local price snapshots found."] if no_snapshots else []),
            "",
            "## Top by markout_score",
            _summary_table(top_score, ["proxy_wallet", "markout_score", "n_marked_trades", "hit_rate_300s", "volume_weighted_markout_300s", "warnings"]),
            "",
            "## Top by volume-weighted 5m markout",
            _summary_table(top_vw, ["proxy_wallet", "volume_weighted_markout_300s", "notional_markout_300s", "n_marked_trades", "hit_rate_300s", "markout_score"]),
            "",
            "## Top by hit rate (sample-filtered)",
            _summary_table(top_hit, ["proxy_wallet", "hit_rate_300s", "n_marked_trades", "volume_weighted_markout_300s", "markout_score", "warnings"]),
            "",
            "## Negative markouts",
            _summary_table(negative, ["proxy_wallet", "volume_weighted_markout_300s", "notional_markout_300s", "n_marked_trades", "hit_rate_300s", "warnings"]),
            "",
            "## Limitations",
            "- Ex-post diagnostics only; this is not an execution or live-trading system.",
            "- Local snapshots can be incomplete, sparse, stale, or missing full market history.",
            "- Slippage, fees, queue priority, fill delay, and real execution latency are not modeled.",
            "- takerOnly trade collection can miss maker behavior and market-maker-like inventory effects.",
            "- A wallet profile is not a person, bot, or entity identity claim.",
            "- Copy-trading is not assumed profitable and is not implemented here.",
            "- Research-only artifacts; no auth, signing, wallets, order posting, cancellation, broker, execution, paper, or live trading integration.",
            "",
        ]
    )


def _profile_table(rows: list[WalletProfile], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        data = asdict(row)
        lines.append("| " + " | ".join(_fmt(data.get(column, "")) for column in columns) + " |")
    return "\n".join(lines)


def _summary_table(rows: list[WalletMarkoutSummary], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        data = asdict(row)
        lines.append("| " + " | ".join(_fmt(data.get(column, "")) for column in columns) + " |")
    return "\n".join(lines)


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, default=str)[:200].replace("|", "\\|")
    return str(value).replace("|", "\\|")[:200]
