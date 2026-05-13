"""Reports for universe-scale smart-wallet wallet-level flow research."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

SAFETY_TEXT = (
    "Diagnostic wallet-level flow only. Public/read-only data and local artifacts; "
    "no auth, private keys, signing, orders, cancellations, broker, execution, "
    "paper/live trading, or copy-trading. Labels are descriptive strategy inference, "
    "not proof of bot identity and not proof of tradable alpha."
)


def render_universe_conclusions(
    *,
    campaign_dir: str | Path,
    metadata: dict[str, Any],
    market_summary: pd.DataFrame,
    wallet_features: pd.DataFrame,
    strategy_features: pd.DataFrame,
    watchlist: pd.DataFrame,
) -> str:
    """Render a concise Markdown report for a universe-scale campaign."""
    active = _active_counts(wallet_features)
    tier_counts = _counts(watchlist, "tier")
    strategy_counts = _counts(strategy_features, "classification")
    lines = [
        "# Smart Wallet Universe-Scale Conclusions",
        "",
        "## Safety boundary",
        SAFETY_TEXT,
        "",
        "## Campaign summary",
        f"- campaign_dir: `{campaign_dir}`",
        f"- markets_attempted: {metadata.get('markets_attempted', 0)}",
        f"- markets_succeeded: {metadata.get('markets_succeeded', 0)}",
        f"- markets_partial: {metadata.get('markets_partial', 0)}",
        f"- markets_failed: {metadata.get('markets_failed', 0)}",
        f"- total_trades_collected: {metadata.get('total_trades_collected', 0)}",
        f"- total_unique_wallets: {metadata.get('total_unique_wallets', 0)}",
        f"- target_wallets: {metadata.get('target_wallets', 0)}",
        f"- target_reached: {metadata.get('target_reached', False)}",
        f"- throttle_seconds: {metadata.get('throttle_seconds', 0)}",
        "",
        "## Active wallet counts",
        f"- >=5 trades: {active.get('active_wallets_ge_5', 0)}",
        f"- >=10 trades: {active.get('active_wallets_ge_10', 0)}",
        f"- >=25 trades: {active.get('active_wallets_ge_25', 0)}",
        f"- >=50 trades: {active.get('active_wallets_ge_50', 0)}",
        f"- >=100 trades: {active.get('active_wallets_ge_100', 0)}",
        "",
        "## Watchlist tiers",
        f"- Tier A: {tier_counts.get('A', 0)}",
        f"- Tier B: {tier_counts.get('B', 0)}",
        f"- Tier C: {tier_counts.get('C', 0)}",
        "",
        "## Strategy pattern counts",
        *[f"- {label}: {count}" for label, count in strategy_counts.items()],
        "",
        "## Top watchlist wallets",
    ]
    if watchlist.empty:
        lines.append("- No wallets met conservative Tier A/B/C thresholds; no Tier A was forced.")
    else:
        for _, row in watchlist.head(20).iterrows():
            lines.append(
                "- "
                f"Tier {row.get('tier', '')} `{row.get('short_wallet') or row.get('proxy_wallet')}` — "
                f"{row.get('classification', 'UNKNOWN')}; markets={_int(row.get('n_markets_seen'))}; "
                f"trades={_int(row.get('total_trades'))}; gross={_float(row.get('total_gross_volume')):.2f}; "
                f"score={_float(row.get('universe_research_score')):.2f}; {row.get('reason_short', '')}"
            )
    lines.extend(
        [
            "",
            "## Alpha readiness / research gate",
            "- Current likely state: Gate 0 — descriptive wallet-level flow.",
            "- Blockers: no BBO coverage, no valid markouts, no executable markout, no delay/slippage controls, no control group.",
            "- Next action: prospective BBO capture and explicit control-wallet design before any stronger research claim.",
            "",
            "## Practical feasibility note",
            "- A 100k wallet target depends on public endpoint pagination, market coverage, duplicate overlap, and rate limits. This runner can resume bounded campaigns, but it must not run unbounded crawls.",
            "- If Stage 1 produces only a few thousand unique wallets from 100 markets, reaching 100k requires many more selected markets and likely multiple resumed sessions respecting public API limits.",
            "",
            "## Limitations",
            "- Public API data can be delayed, incomplete, duplicated, schema-shifted, or capped by offset/pagination behavior.",
            "- Wallet-level flow is not a person/bot identity. Multiple actors can use one wallet; one actor can use many wallets.",
            "- Strategy labels are transparent heuristics for descriptive triage only, not ML and not trading signals.",
            "- No markout conclusion is valid without prospective BBO coverage, delay/slippage controls, and a control group.",
            "",
        ]
    )
    return "\n".join(lines)


def write_universe_conclusions(
    output_dir: str | Path,
    *,
    metadata: dict[str, Any],
    market_summary: pd.DataFrame,
    wallet_features: pd.DataFrame,
    strategy_features: pd.DataFrame,
    watchlist: pd.DataFrame,
) -> Path:
    path = Path(output_dir) / "smart_wallet_universe_conclusions.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_universe_conclusions(
            campaign_dir=Path(output_dir),
            metadata=metadata,
            market_summary=market_summary,
            wallet_features=wallet_features,
            strategy_features=strategy_features,
            watchlist=watchlist,
        ),
        encoding="utf-8",
    )
    return path


def _active_counts(wallet_features: pd.DataFrame) -> dict[str, int]:
    output = {}
    if wallet_features is None or wallet_features.empty or "total_trades" not in wallet_features.columns:
        for threshold in [5, 10, 25, 50, 100]:
            output[f"active_wallets_ge_{threshold}"] = 0
        return output
    trades = pd.to_numeric(wallet_features["total_trades"], errors="coerce").fillna(0)
    for threshold in [5, 10, 25, 50, 100]:
        output[f"active_wallets_ge_{threshold}"] = int((trades >= threshold).sum())
    return output


def _counts(frame: pd.DataFrame, column: str) -> dict[str, int]:
    if frame is None or frame.empty or column not in frame.columns:
        return {}
    return {str(key): int(value) for key, value in frame[column].fillna("UNKNOWN").astype(str).value_counts().sort_index().items()}


def _int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
