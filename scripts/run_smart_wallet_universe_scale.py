#!/usr/bin/env python3
"""Run a bounded universe-scale smart-wallet wallet-level flow campaign.

Example:

PYTHONPATH=src python3 scripts/run_smart_wallet_universe_scale.py \
  --output-dir data/reports/smart_wallets \
  --market-source both \
  --categories sports,crypto,politics,finance,economics \
  --max-markets 1000 \
  --target-wallets 100000 \
  --trade-page-size 1000 \
  --max-market-trade-pages 4 \
  --max-market-trades 4000 \
  --sleep-seconds 0.25 \
  --resume \
  --use-cache

Safety: public/read-only endpoints and local files only. No auth, keys,
signing, orders, cancellations, broker, execution, paper/live trading, or
copy-trading. Outputs are descriptive wallet-level flow diagnostics only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pm_sports.research.smart_wallets.universe.campaign import UniverseCampaignConfig, run_universe_campaign

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    output_dir = _resolve_path(args.output_dir)
    campaign_dir = _resolve_path(args.campaign_dir) if args.campaign_dir else _resume_campaign_dir(output_dir) if args.resume else None
    categories = _split_csv(args.categories)
    config = UniverseCampaignConfig(
        output_dir=output_dir,
        campaign_dir=campaign_dir,
        market_source=args.market_source,
        categories=categories,
        max_markets=args.max_markets,
        min_volume=args.min_volume,
        include_closed=args.include_closed,
        target_wallets=args.target_wallets,
        trade_page_size=args.trade_page_size,
        max_market_trade_pages=args.max_market_trade_pages,
        max_market_trades=args.max_market_trades,
        sleep_seconds=args.sleep_seconds,
        resume=args.resume,
        use_cache=args.use_cache,
        cache_dir=_resolve_path(args.cache_dir),
        taker_only=args.taker_only,
        project_root=PROJECT_ROOT,
        gamma_timeout=args.gamma_timeout,
    )
    print("# Universe-scale smart-wallet campaign")
    print("Safety: diagnostic wallet-level flow only; public/read-only endpoints; no auth, keys, signing, orders, broker, execution, paper/live trading, or copy-trading.")
    print(f"output_dir: {output_dir}")
    if campaign_dir:
        print(f"resuming_campaign_dir: {campaign_dir}")
    print(f"market_source: {args.market_source}")
    print(f"categories: {','.join(categories) if categories else 'all/unknown'}")
    print(f"caps: max_markets={args.max_markets}, target_wallets={args.target_wallets}, page_size={args.trade_page_size}, max_pages={args.max_market_trade_pages}, max_market_trades={args.max_market_trades}")

    result = run_universe_campaign(config)
    print_final_worker_summary(result)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bounded universe-scale smart-wallet wallet-level flow research runner.")
    parser.add_argument("--output-dir", default="data/reports/smart_wallets")
    parser.add_argument("--campaign-dir", default="", help="Optional existing/new campaign dir. Required for deterministic resume across shells.")
    parser.add_argument("--market-source", choices=["local", "gamma", "both"], default="both")
    parser.add_argument("--categories", default="", help="Comma-separated optional categories, e.g. sports,crypto,politics")
    parser.add_argument("--max-markets", type=int, default=500)
    parser.add_argument("--min-volume", type=float, default=0.0)
    parser.add_argument("--include-closed", action="store_true", default=False)
    parser.add_argument("--target-wallets", type=int, default=100_000)
    parser.add_argument("--trade-page-size", type=int, default=1_000)
    parser.add_argument("--max-market-trade-pages", type=int, default=4)
    parser.add_argument("--max-market-trades", type=int, default=4_000)
    parser.add_argument("--sleep-seconds", type=float, default=0.25)
    parser.add_argument("--resume", action="store_true", default=False)
    parser.add_argument("--use-cache", action="store_true", default=False)
    parser.add_argument("--cache-dir", default="data/cache/smart_wallets/universe_scale")
    parser.add_argument("--taker-only", action="store_true", default=False)
    parser.add_argument("--gamma-timeout", type=float, default=20.0)
    return parser.parse_args(argv)


def print_final_worker_summary(result: dict[str, Any]) -> None:
    metadata = result.get("metadata", {}) if isinstance(result.get("metadata"), dict) else {}
    watchlist = result.get("watchlist") if isinstance(result.get("watchlist"), pd.DataFrame) else pd.DataFrame()
    strategy = result.get("strategy_features") if isinstance(result.get("strategy_features"), pd.DataFrame) else pd.DataFrame()
    print("\n# Final worker summary")
    print(f"output_folder: {result.get('campaign_dir')}")
    for key in [
        "markets_attempted",
        "markets_succeeded",
        "markets_partial",
        "markets_failed",
        "total_unique_wallets",
        "total_trades_collected",
        "active_wallets_ge_5",
        "active_wallets_ge_10",
        "active_wallets_ge_25",
        "active_wallets_ge_50",
        "active_wallets_ge_100",
        "target_wallets",
        "target_reached",
        "elapsed_seconds",
        "pagination_offset_caps_detected",
    ]:
        print(f"{key}: {metadata.get(key)}")
    print(f"watchlist_tier_counts: {metadata.get('watchlist_tier_counts', {})}")
    print(f"strategy_pattern_counts: {metadata.get('strategy_pattern_counts', {})}")
    print("top_20_watchlist:")
    if watchlist.empty:
        print("- none")
    else:
        cols = ["short_wallet", "classification", "n_markets_seen", "total_trades", "total_gross_volume", "universe_research_score", "reason_short"]
        for _, row in watchlist.head(20).iterrows():
            print(
                "- "
                f"{row.get('short_wallet') or row.get('proxy_wallet')}: "
                f"tier={row.get('tier')} classification={row.get('classification')} "
                f"markets={row.get('n_markets_seen')} trades={row.get('total_trades')} "
                f"gross={float(row.get('total_gross_volume') or 0.0):.2f} "
                f"score={float(row.get('universe_research_score') or 0.0):.2f} "
                f"reason={row.get('reason_short', '')}"
            )
    if not strategy.empty and "classification" in strategy.columns:
        print("\nclassification_counts:")
        for label, count in strategy["classification"].value_counts().sort_index().items():
            print(f"- {label}: {count}")
    print("\nSafety confirmation: public/read-only wallet-level flow diagnostics only; no auth, private keys, signing, orders, cancellations, broker, execution, paper/live trading, or copy-trading.")
    print("Interpretation: candidate systematic wallet / descriptive strategy inference / execution pattern only; not proof of bot identity and not proof of tradable alpha.")


def _split_csv(value: str) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _resolve_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (PROJECT_ROOT / path).resolve()


def _resume_campaign_dir(output_dir: Path) -> Path | None:
    if not output_dir.exists():
        return None
    candidates = sorted(output_dir.glob("universe_scale_*"), key=lambda path: path.stat().st_mtime if path.exists() else 0.0, reverse=True)
    for candidate in candidates:
        checkpoint = candidate / "universe_checkpoint.json"
        if not checkpoint.exists():
            continue
        try:
            payload = json.loads(checkpoint.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not bool(payload.get("completed")):
            return candidate
    return None


if __name__ == "__main__":
    raise SystemExit(main())
