#!/usr/bin/env python3
"""Run a bounded smart-wallet universe campaign across known markets.

Research-only safety contract: this script uses public/read-only collection
helpers and local CSV aggregation. It does not authenticate, sign, place orders,
cancel orders, touch brokers, use execution/paper modules, copy-trade, or claim
wallet identity/tradable alpha.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

# Allows both `PYTHONPATH=src ...` and direct checkout execution.
SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pm_sports.research.smart_wallets.collector import collect_market_smart_wallets
from pm_sports.research.smart_wallets.markouts import run_smart_wallet_markout_analysis
from pm_sports.research.smart_wallets.profiles import build_wallet_profiles
from pm_sports.research.smart_wallets.reports import write_smart_wallet_report
from pm_sports.research.smart_wallets.systematics import (
    MARKET_MAKER_LIKE,
    NO_TRADES_FOUND,
    LOW_SAMPLE,
    SYSTEMATIC_TAKER_CANDIDATE,
    build_systematic_wallet_features,
    write_systematic_wallet_report,
)

DEFAULT_CONDITION_IDS = [
    "0x874ebda8777785b3ab9cf2348d6356e6b4e3c802e621587f491642650927424a",
    "0xbd1b3673631c04c69b8be73c9f22c3cbe8aadc5c9a2b6c624d730256ce06ed35",
    "0x39acfa13ac6e8b00833ad24afabcb4df7527858c6e7b1b7a12850e315f4cc91a",
    "0x435080a9623e38259b03f476c956ca9e3cfa986fcaa13f25b08cc4d880081994",
    "0x68abe83b08646be0803605ddb574725e58118d39645eb86279ce8eb2debb8c31",
    "0x75cd8d46b4badb73ad2343738f4620537000c1842b67efc62d768f6bfd8a9415",
    "0x8e51213b3fb73501a9f4d7594a207847b384c458446e876e9964f30a8d64db90",
    "0xaec2f3ee61324ce369256cafbc24846363f2c8ce4480caa60426f1284d24311e",
    "0xcc49adab5b982e3a6c989eb967dbc3a919207df6e2f03160506d3148c2908afd",
]

SYSTEMATIC_LABELS = {SYSTEMATIC_TAKER_CANDIDATE, MARKET_MAKER_LIKE}
LOW_INFORMATION_LABELS = {LOW_SAMPLE, NO_TRADES_FOUND}

UNIVERSE_WALLET_FEATURE_COLUMNS = [
    "proxy_wallet",
    "n_markets_seen",
    "condition_ids_seen",
    "total_trades",
    "total_gross_volume",
    "total_realized_pnl",
    "total_total_pnl",
    "total_cash_pnl",
    "avg_score",
    "max_score",
    "median_score",
    "best_classification",
    "classification_counts",
    "count_systematic_taker_candidate",
    "count_market_maker_like",
    "count_noisy_active",
    "count_directional_holder",
    "count_low_sample",
    "count_no_trades_found",
    "avg_repeated_size_ratio",
    "max_repeated_size_ratio",
    "avg_interarrival_cv",
    "median_interarrival_seconds",
    "avg_buy_sell_balance",
    "n_assets",
    "n_outcomes",
    "first_trade_ts",
    "last_trade_ts",
    "active_duration_seconds",
    "trades_per_market_avg",
    "gross_volume_per_market_avg",
    "n_feature_rows",
    "n_profile_rows",
]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    condition_ids = load_condition_ids(args.condition_ids_file) if args.condition_ids_file else list(DEFAULT_CONDITION_IDS)
    timestamp = utc_timestamp_for_path()
    campaign_dir = Path(args.output_dir) / f"universe_campaign_{timestamp}"
    campaign_dir.mkdir(parents=True, exist_ok=True)

    print("# Smart-wallet universe campaign (read-only)")
    print(f"campaign_dir: {campaign_dir}")
    print(f"markets_requested: {len(condition_ids)}")

    market_rows: list[dict[str, Any]] = []
    all_profiles: list[pd.DataFrame] = []
    all_trades: list[pd.DataFrame] = []
    all_positions: list[pd.DataFrame] = []
    all_features: list[pd.DataFrame] = []
    errors: list[dict[str, Any]] = []

    started_at = now_iso()
    for index, condition_id in enumerate(condition_ids, start=1):
        short = safe_condition_short(condition_id)
        run_dir = campaign_dir / f"{index:02d}_{short}"
        row: dict[str, Any] = {
            "condition_id": condition_id,
            "output_dir": str(run_dir),
            "status": "started",
        }
        print(f"\n[{index}/{len(condition_ids)}] collecting {condition_id}")
        try:
            dataset = collect_market_smart_wallets(
                condition_id=condition_id,
                top_wallets=args.top_wallets,
                sort_by=args.sort_by,
                include_trades=True,
                taker_only=args.taker_only,
                max_position_pages=args.max_position_pages,
                position_page_size=args.position_page_size,
                trade_page_size=args.trade_page_size,
                max_trades_per_wallet=args.max_trades_per_wallet,
                max_trade_pages_per_wallet=args.max_trade_pages_per_wallet,
                sleep_seconds=args.sleep_seconds,
                allow_large_scan=True,
                use_cache=args.use_cache,
                cache_dir=args.cache_dir,
                wallet_source="trades",
                max_market_trade_pages=args.max_market_trade_pages,
                max_market_trades=args.max_market_trades,
            )
            positions = list(dataset.positions)
            trades = list(dataset.trades)
            profiles = build_wallet_profiles(positions, trades)
            metadata = dict(dataset.meta or {})
            metadata.update({"campaign_dir": str(campaign_dir), "campaign_market_index": index})
            write_smart_wallet_report(condition_id, positions, trades, profiles, run_dir, metadata=metadata)

            if args.with_markouts:
                run_smart_wallet_markout_analysis(
                    input_dir=run_dir,
                    condition_id=condition_id,
                    price_source=args.price_source,
                    output_dir=run_dir,
                )

            trades_df = read_csv(run_dir / "smart_wallet_trades.csv")
            profiles_df = read_csv(run_dir / "smart_wallet_profiles.csv")
            positions_df = read_csv(run_dir / "smart_wallet_positions.csv")
            features_df = build_systematic_wallet_features(trades_df, profiles_df=profiles_df, positions_df=positions_df)
            write_systematic_wallet_report(
                features_df,
                run_dir,
                title=f"Systematic Wallet Behavior Analysis: {short}",
                context=f"condition_id={condition_id}; campaign_dir={campaign_dir}",
            )

            for frame in [trades_df, profiles_df, positions_df, features_df]:
                if not frame.empty:
                    frame.insert(0, "source_output_dir", str(run_dir))
                    if "condition_id" not in frame.columns:
                        frame.insert(1, "condition_id", condition_id)
                    else:
                        frame["condition_id"] = frame["condition_id"].fillna(condition_id).replace("", condition_id)

            all_trades.append(trades_df)
            all_profiles.append(profiles_df)
            all_positions.append(positions_df)
            all_features.append(features_df)

            active_ge_5 = count_active(features_df, 5)
            active_ge_10 = count_active(features_df, 10)
            candidate_count = count_candidates(features_df)
            row.update(
                {
                    "status": "succeeded",
                    "positions": len(positions_df),
                    "trades": len(trades_df),
                    "profiles": len(profiles_df),
                    "systematic_feature_wallets": len(features_df),
                    "active_wallets_n_trades_ge_5": active_ge_5,
                    "active_wallets_n_trades_ge_10": active_ge_10,
                    "candidate_systematic_wallets": candidate_count,
                    "market_trade_pages_fetched": metadata.get("market_trade_pages_fetched", 0),
                    "partial_market_trade_collection": bool(metadata.get("partial_market_trade_collection", False)),
                    "warnings": join_warnings(metadata.get("warnings", [])),
                    "errors": "",
                }
            )
            print(
                f"succeeded: trades={len(trades_df)} profiles={len(profiles_df)} "
                f"features={len(features_df)} candidates={candidate_count} "
                f"partial={row['partial_market_trade_collection']}"
            )
        except Exception as exc:  # Continue the campaign if one market fails.
            error = {"condition_id": condition_id, "output_dir": str(run_dir), "error": f"{type(exc).__name__}: {exc}"}
            errors.append(error)
            row.update(
                {
                    "status": "failed",
                    "positions": 0,
                    "trades": 0,
                    "profiles": 0,
                    "systematic_feature_wallets": 0,
                    "active_wallets_n_trades_ge_5": 0,
                    "active_wallets_n_trades_ge_10": 0,
                    "candidate_systematic_wallets": 0,
                    "market_trade_pages_fetched": 0,
                    "partial_market_trade_collection": False,
                    "warnings": "",
                    "errors": error["error"],
                }
            )
            print(f"failed: {error['error']}", file=sys.stderr)
        market_rows.append(row)
        if args.sleep_seconds > 0 and index < len(condition_ids):
            time.sleep(args.sleep_seconds)

    profiles_all = concat_frames(all_profiles)
    trades_all = concat_frames(all_trades)
    positions_all = concat_frames(all_positions)
    features_all = concat_frames(all_features)
    market_summary = pd.DataFrame(market_rows)
    wallet_features = build_universe_wallet_features(profiles_all, trades_all, positions_all, features_all)
    watchlist = build_watchlist(wallet_features)
    conclusions = render_conclusions(
        campaign_dir=campaign_dir,
        market_summary=market_summary,
        wallet_features=wallet_features,
        watchlist=watchlist,
        errors=errors,
        started_at=started_at,
        finished_at=now_iso(),
        args=args,
    )

    market_summary.to_csv(campaign_dir / "smart_wallet_universe_market_summary.csv", index=False)
    wallet_features.to_csv(campaign_dir / "smart_wallet_universe_wallet_features.csv", index=False)
    watchlist.to_csv(campaign_dir / "smart_wallet_universe_watchlist.csv", index=False)
    (campaign_dir / "smart_wallet_universe_conclusions.md").write_text(conclusions, encoding="utf-8")
    metadata = build_campaign_metadata(args, condition_ids, campaign_dir, market_summary, wallet_features, watchlist, errors, started_at)
    (campaign_dir / "smart_wallet_universe_campaign_metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True, default=str), encoding="utf-8"
    )

    print_final_summary(campaign_dir, market_summary, wallet_features, watchlist)
    print("Safety: public/read-only GET collection plus local/offline aggregation only; no auth, keys, signing, orders, broker, execution, paper/live trading, or copy-trading.")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run bounded smart-wallet collection and systematics across a condition-id universe.")
    parser.add_argument("--output-dir", default="data/reports/smart_wallets")
    parser.add_argument("--condition-ids-file", default=None)
    parser.add_argument("--top-wallets", type=int, default=300)
    parser.add_argument("--sort-by", default="TOTAL_PNL")
    parser.add_argument("--taker-only", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-position-pages", type=int, default=3)
    parser.add_argument("--position-page-size", type=int, default=500)
    parser.add_argument("--trade-page-size", type=int, default=1000)
    parser.add_argument("--max-market-trade-pages", type=int, default=10)
    parser.add_argument("--max-market-trades", type=int, default=10000)
    parser.add_argument("--max-trade-pages-per-wallet", type=int, default=1)
    parser.add_argument("--max-trades-per-wallet", type=int, default=1000)
    parser.add_argument("--min-trades", type=int, default=5)
    parser.add_argument("--sleep-seconds", type=float, default=0.2)
    parser.add_argument("--use-cache", action="store_true", default=False)
    parser.add_argument("--cache-dir", default="data/cache/smart_wallets")
    parser.add_argument("--with-markouts", action="store_true", default=False)
    parser.add_argument("--price-source", default="auto")
    return parser.parse_args(argv)


def load_condition_ids(path: str | Path) -> list[str]:
    values: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        values.append(clean.split(",")[0].strip())
    return list(dict.fromkeys(values))


def build_universe_wallet_features(
    profiles: pd.DataFrame,
    trades: pd.DataFrame,
    positions: pd.DataFrame,
    features: pd.DataFrame,
) -> pd.DataFrame:
    wallets = sorted(
        set(non_empty_values(profiles, "proxy_wallet"))
        | set(non_empty_values(trades, "proxy_wallet"))
        | set(non_empty_values(positions, "proxy_wallet"))
        | set(non_empty_values(features, "proxy_wallet"))
    )
    rows: list[dict[str, Any]] = []
    for wallet in wallets:
        p = subset_wallet(profiles, wallet)
        t = subset_wallet(trades, wallet)
        pos = subset_wallet(positions, wallet)
        f = subset_wallet(features, wallet)
        condition_ids = sorted(
            set(non_empty_values(p, "condition_id"))
            | set(non_empty_values(t, "condition_id"))
            | set(non_empty_values(pos, "condition_id"))
            | set(non_empty_values(f, "condition_id"))
        )
        score_series = numeric(f, "systematic_behavior_score")
        class_counts = Counter(str(value) for value in f.get("classification", pd.Series(dtype=str)).dropna().tolist() if str(value)) if not f.empty else Counter()
        best_classification = best_classification_from(f)
        total_trades = int(max(numeric(t, "size").count(), numeric(p, "n_trades").sum(), numeric(f, "n_trades").sum()))
        total_gross_volume = first_positive_sum([numeric(t, "size") * numeric(t, "price"), numeric(p, "gross_volume"), numeric(f, "gross_volume")])
        first_ts, last_ts = first_last_timestamp(t, p, f)
        n_markets_seen = len(condition_ids)
        rows.append(
            {
                "proxy_wallet": wallet,
                "n_markets_seen": n_markets_seen,
                "condition_ids_seen": ";".join(condition_ids),
                "total_trades": total_trades,
                "total_gross_volume": total_gross_volume,
                "total_realized_pnl": numeric(p, "realized_pnl").sum(skipna=True),
                "total_total_pnl": numeric(p, "total_pnl").sum(skipna=True),
                "total_cash_pnl": numeric(p, "cash_pnl").sum(skipna=True),
                "avg_score": safe_stat(score_series, "mean"),
                "max_score": safe_stat(score_series, "max"),
                "median_score": safe_stat(score_series, "median"),
                "best_classification": best_classification,
                "classification_counts": json.dumps(dict(sorted(class_counts.items())), sort_keys=True),
                "count_systematic_taker_candidate": int(class_counts.get(SYSTEMATIC_TAKER_CANDIDATE, 0)),
                "count_market_maker_like": int(class_counts.get(MARKET_MAKER_LIKE, 0)),
                "count_noisy_active": int(class_counts.get("NOISY_ACTIVE", 0)),
                "count_directional_holder": int(class_counts.get("DIRECTIONAL_HOLDER", 0)),
                "count_low_sample": int(class_counts.get(LOW_SAMPLE, 0)),
                "count_no_trades_found": int(class_counts.get(NO_TRADES_FOUND, 0)),
                "avg_repeated_size_ratio": safe_stat(numeric(f, "repeated_size_ratio"), "mean"),
                "max_repeated_size_ratio": safe_stat(numeric(f, "repeated_size_ratio"), "max"),
                "avg_interarrival_cv": safe_stat(numeric(f, "interarrival_cv"), "mean"),
                "median_interarrival_seconds": safe_stat(numeric(f, "median_interarrival_seconds"), "median"),
                "avg_buy_sell_balance": safe_stat(numeric(f, "buy_sell_balance"), "mean"),
                "n_assets": int(max(nunique(t, "asset"), safe_stat(numeric(f, "n_assets"), "max") or 0, nunique(pos, "asset"))),
                "n_outcomes": int(max(nunique(t, "outcome"), safe_stat(numeric(f, "n_outcomes"), "max") or 0, nunique(pos, "outcome"))),
                "first_trade_ts": first_ts,
                "last_trade_ts": last_ts,
                "active_duration_seconds": active_duration_seconds(first_ts, last_ts),
                "trades_per_market_avg": safe_div(total_trades, n_markets_seen),
                "gross_volume_per_market_avg": safe_div(total_gross_volume, n_markets_seen),
                "n_feature_rows": len(f),
                "n_profile_rows": len(p),
            }
        )
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=UNIVERSE_WALLET_FEATURE_COLUMNS)
    df = df.reindex(columns=UNIVERSE_WALLET_FEATURE_COLUMNS)
    df = df.sort_values(["n_markets_seen", "total_trades", "total_gross_volume", "max_score"], ascending=[False, False, False, False])
    return df


def build_watchlist(wallet_features: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    if wallet_features.empty:
        return pd.DataFrame(columns=["tier", *UNIVERSE_WALLET_FEATURE_COLUMNS, "reason"])
    for _, row in wallet_features.iterrows():
        tier = ""
        reason_parts: list[str] = []
        n_markets = int_float(row.get("n_markets_seen"))
        total_trades = int_float(row.get("total_trades"))
        gross = float_or_zero(row.get("total_gross_volume"))
        max_score = float_or_zero(row.get("max_score"))
        avg_score = float_or_zero(row.get("avg_score"))
        low_info_count = int_float(row.get("count_low_sample")) + int_float(row.get("count_no_trades_found"))
        feature_rows = max(int_float(row.get("n_feature_rows")), 1)
        mostly_low_info = low_info_count / feature_rows > 0.5
        repeated = float_or_zero(row.get("max_repeated_size_ratio"))
        systematic_hits = int_float(row.get("count_systematic_taker_candidate")) + int_float(row.get("count_market_maker_like"))

        if n_markets >= 2 and total_trades >= 25 and gross > 1000 and max_score >= 55 and not mostly_low_info:
            tier = "A"
            reason_parts.append("multi-market, active, >$1k gross volume, high systematic-behavior score")
        elif total_trades >= 15 and gross > 500 and (max_score >= 65 or systematic_hits >= 1 or repeated >= 0.5):
            tier = "B"
            reason_parts.append("active single/repeated-market candidate with >$500 gross volume")
        elif total_trades >= 5 and (max_score >= 25 or systematic_hits >= 1 or repeated >= 0.35 or n_markets >= 2):
            tier = "C"
            reason_parts.append("interesting wallet-level flow but lower sample or weaker cross-market evidence")
        if not tier:
            continue
        reason_parts.append(f"markets={n_markets}")
        reason_parts.append(f"trades={total_trades}")
        reason_parts.append(f"gross_volume={gross:.2f}")
        reason_parts.append(f"max_score={max_score:.2f}")
        reason_parts.append(f"avg_score={avg_score:.2f}")
        reason_parts.append(f"best_classification={row.get('best_classification', '')}")
        out = row.to_dict()
        out["tier"] = tier
        out["reason"] = "; ".join(reason_parts)
        rows.append(out)
    result = pd.DataFrame(rows)
    if not result.empty:
        tier_order = {"A": 0, "B": 1, "C": 2}
        result["_tier_order"] = result["tier"].map(tier_order).fillna(9)
        result = result.sort_values(["_tier_order", "n_markets_seen", "total_trades", "total_gross_volume", "max_score"], ascending=[True, False, False, False, False]).drop(columns=["_tier_order"])
    return result


def render_conclusions(
    *,
    campaign_dir: Path,
    market_summary: pd.DataFrame,
    wallet_features: pd.DataFrame,
    watchlist: pd.DataFrame,
    errors: list[dict[str, Any]],
    started_at: str,
    finished_at: str,
    args: argparse.Namespace,
) -> str:
    succeeded = int((market_summary.get("status", pd.Series(dtype=str)) == "succeeded").sum()) if not market_summary.empty else 0
    attempted = len(market_summary)
    partial = int(market_summary.get("partial_market_trade_collection", pd.Series(dtype=bool)).fillna(False).astype(bool).sum()) if not market_summary.empty else 0
    total_trades = int(market_summary.get("trades", pd.Series(dtype=float)).fillna(0).sum()) if not market_summary.empty else 0
    unique_wallets = int(wallet_features["proxy_wallet"].nunique()) if not wallet_features.empty and "proxy_wallet" in wallet_features.columns else 0
    active5 = int((pd.to_numeric(wallet_features.get("total_trades", pd.Series(dtype=float)), errors="coerce").fillna(0) >= 5).sum()) if not wallet_features.empty else 0
    active10 = int((pd.to_numeric(wallet_features.get("total_trades", pd.Series(dtype=float)), errors="coerce").fillna(0) >= 10).sum()) if not wallet_features.empty else 0
    active25 = int((pd.to_numeric(wallet_features.get("total_trades", pd.Series(dtype=float)), errors="coerce").fillna(0) >= 25).sum()) if not wallet_features.empty else 0
    tier_counts = watchlist["tier"].value_counts().to_dict() if not watchlist.empty and "tier" in watchlist.columns else {}
    top_lines = []
    if not watchlist.empty:
        for _, row in watchlist.head(10).iterrows():
            top_lines.append(f"- Tier {row.get('tier')}: `{row.get('proxy_wallet')}` — {row.get('reason')}")
    return "\n".join(
        [
            "# Smart Wallet Universe Conclusions",
            "",
            "## Scope and safety",
            "This is descriptive, wallet-level flow research over public/read-only data. A wallet in this report is a candidate systematic wallet only when the observed flow fits transparent heuristics; this is not proof of bot identity, person identity, or tradable alpha.",
            "No authentication, private keys, signing, orders, cancellations, broker, execution, paper/live trading, or copy-trading are used by this campaign.",
            "",
            "## Campaign parameters",
            f"- campaign_dir: `{campaign_dir}`",
            f"- started_at: {started_at}",
            f"- finished_at: {finished_at}",
            f"- top_wallets: {args.top_wallets}",
            f"- wallet_source: trades",
            f"- max_market_trade_pages: {args.max_market_trade_pages}",
            f"- max_market_trades: {args.max_market_trades}",
            f"- trade_page_size: {args.trade_page_size}",
            f"- max_trade_pages_per_wallet: {args.max_trade_pages_per_wallet}",
            f"- min_trades: {args.min_trades}",
            f"- with_markouts: {args.with_markouts}",
            "",
            "## Market coverage",
            f"- Markets attempted: {attempted}",
            f"- Markets succeeded: {succeeded}",
            f"- Markets failed: {attempted - succeeded}",
            f"- Markets with partial market-trade collection warnings: {partial}",
            f"- Total trade rows collected across succeeded market runs: {total_trades}",
            "",
            "## Wallet universe summary",
            f"- Unique wallets observed: {unique_wallets}",
            f"- Active wallets with >=5 trades: {active5}",
            f"- Active wallets with >=10 trades: {active10}",
            f"- Active wallets with >=25 trades: {active25}",
            f"- Watchlist Tier A/B/C counts: A={tier_counts.get('A', 0)}, B={tier_counts.get('B', 0)}, C={tier_counts.get('C', 0)}",
            "",
            "## Watchlist interpretation",
            *(top_lines or ["- No watchlist rows met the conservative Tier A/B/C thresholds. No candidates were forced."]),
            "",
            "## Main conclusions",
            "- The universe files provide a reusable candidate systematic wallet research layer across markets, with per-market status and wallet-level aggregates.",
            "- Tier A/B/C labels are triage buckets for further descriptive review, not an identity claim and not an execution signal.",
            "- Repeated size, timing regularity, gross volume, and cross-market recurrence are useful descriptive filters, but they need manual review and robustness checks.",
            "",
            "## Main limitations",
            "- Public API pagination can stop early at historical offset caps or other HTTP errors; partial markets are flagged and retained rather than silently treated as complete.",
            "- Trade availability and field semantics depend on the public Data API response; missing trades, duplicated rows, stale fields, or market-specific quirks can affect aggregates.",
            "- Wallet-level flow is not the same as an actor, bot, or person. Multiple actors can use a wallet and one actor can use multiple wallets.",
            "- These heuristics do not establish predictive power or tradable alpha; markouts are off by default and require compatible local snapshots to analyze later.",
            *( ["", "## Errors", *[f"- `{item['condition_id']}`: {item['error']}" for item in errors]] if errors else [] ),
        ]
    )


def build_campaign_metadata(args: argparse.Namespace, condition_ids: list[str], campaign_dir: Path, market_summary: pd.DataFrame, wallet_features: pd.DataFrame, watchlist: pd.DataFrame, errors: list[dict[str, Any]], started_at: str) -> dict[str, Any]:
    return {
        "campaign_dir": str(campaign_dir),
        "generated_at": now_iso(),
        "started_at": started_at,
        "condition_ids": condition_ids,
        "args": vars(args),
        "markets_attempted": len(market_summary),
        "markets_succeeded": int((market_summary.get("status", pd.Series(dtype=str)) == "succeeded").sum()) if not market_summary.empty else 0,
        "total_unique_wallets": int(wallet_features["proxy_wallet"].nunique()) if not wallet_features.empty and "proxy_wallet" in wallet_features.columns else 0,
        "total_trades_collected": int(market_summary.get("trades", pd.Series(dtype=float)).fillna(0).sum()) if not market_summary.empty else 0,
        "active_wallets_ge_5": active_wallet_count(wallet_features, 5),
        "active_wallets_ge_10": active_wallet_count(wallet_features, 10),
        "active_wallets_ge_25": active_wallet_count(wallet_features, 25),
        "watchlist_tier_counts": watchlist["tier"].value_counts().to_dict() if not watchlist.empty and "tier" in watchlist.columns else {},
        "errors": errors,
        "safety": "public/read-only GET collection and local/offline aggregation only; no auth, keys, signing, orders, broker, execution, paper/live trading, or copy-trading",
    }


def print_final_summary(campaign_dir: Path, market_summary: pd.DataFrame, wallet_features: pd.DataFrame, watchlist: pd.DataFrame) -> None:
    attempted = len(market_summary)
    succeeded = int((market_summary.get("status", pd.Series(dtype=str)) == "succeeded").sum()) if not market_summary.empty else 0
    total_trades = int(market_summary.get("trades", pd.Series(dtype=float)).fillna(0).sum()) if not market_summary.empty else 0
    unique_wallets = int(wallet_features["proxy_wallet"].nunique()) if not wallet_features.empty and "proxy_wallet" in wallet_features.columns else 0
    tier_counts = watchlist["tier"].value_counts().to_dict() if not watchlist.empty and "tier" in watchlist.columns else {}
    print("\n# Campaign aggregate summary")
    print(f"aggregate_folder: {campaign_dir}")
    print(f"markets_attempted: {attempted}")
    print(f"markets_succeeded: {succeeded}")
    print(f"total_unique_wallets: {unique_wallets}")
    print(f"total_trades_collected: {total_trades}")
    print(f"active_wallets_ge_5: {active_wallet_count(wallet_features, 5)}")
    print(f"active_wallets_ge_10: {active_wallet_count(wallet_features, 10)}")
    print(f"active_wallets_ge_25: {active_wallet_count(wallet_features, 25)}")
    print(f"watchlist_tier_A: {tier_counts.get('A', 0)}")
    print(f"watchlist_tier_B: {tier_counts.get('B', 0)}")
    print(f"watchlist_tier_C: {tier_counts.get('C', 0)}")
    print("top_10_watchlist:")
    if watchlist.empty:
        print("- none")
    else:
        for _, row in watchlist.head(10).iterrows():
            print(f"- tier={row.get('tier')} wallet={row.get('proxy_wallet')} reason={row.get('reason')}")


def read_csv(path: Path) -> pd.DataFrame:
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    except FileNotFoundError:
        return pd.DataFrame()


def concat_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [frame for frame in frames if frame is not None and not frame.empty]
    return pd.concat(frames, ignore_index=True, sort=False) if frames else pd.DataFrame()


def count_active(features: pd.DataFrame, min_trades: int) -> int:
    if features.empty or "n_trades" not in features.columns:
        return 0
    return int((pd.to_numeric(features["n_trades"], errors="coerce").fillna(0) >= min_trades).sum())


def count_candidates(features: pd.DataFrame) -> int:
    if features.empty or "classification" not in features.columns:
        return 0
    return int(features["classification"].astype(str).isin(SYSTEMATIC_LABELS).sum())


def active_wallet_count(wallet_features: pd.DataFrame, min_trades: int) -> int:
    if wallet_features.empty or "total_trades" not in wallet_features.columns:
        return 0
    return int((pd.to_numeric(wallet_features["total_trades"], errors="coerce").fillna(0) >= min_trades).sum())


def non_empty_values(df: pd.DataFrame, column: str) -> list[str]:
    if df.empty or column not in df.columns:
        return []
    return [str(value).strip() for value in df[column].dropna().tolist() if str(value).strip()]


def subset_wallet(df: pd.DataFrame, wallet: str) -> pd.DataFrame:
    if df.empty or "proxy_wallet" not in df.columns:
        return pd.DataFrame()
    return df[df["proxy_wallet"].astype(str) == wallet].copy()


def numeric(df: pd.DataFrame, column: str) -> pd.Series:
    if df.empty or column not in df.columns:
        return pd.Series(dtype=float)
    return pd.to_numeric(df[column], errors="coerce")


def safe_stat(series: pd.Series, stat: str) -> float:
    clean = pd.to_numeric(series, errors="coerce").dropna()
    if clean.empty:
        return math.nan
    if stat == "mean":
        return float(clean.mean())
    if stat == "max":
        return float(clean.max())
    if stat == "median":
        return float(clean.median())
    return math.nan


def safe_div(num: float | int, denom: float | int) -> float:
    try:
        denom_f = float(denom)
        if denom_f == 0:
            return 0.0
        return float(num) / denom_f
    except Exception:
        return 0.0


def float_or_zero(value: Any) -> float:
    try:
        out = float(value)
        return 0.0 if math.isnan(out) else out
    except Exception:
        return 0.0


def int_float(value: Any) -> int:
    return int(float_or_zero(value))


def first_positive_sum(series_list: list[pd.Series]) -> float:
    for series in series_list:
        if series is None or series.empty:
            continue
        total = pd.to_numeric(series, errors="coerce").fillna(0).abs().sum()
        if total > 0:
            return float(total)
    return 0.0


def nunique(df: pd.DataFrame, column: str) -> int:
    if df.empty or column not in df.columns:
        return 0
    return int(df[column].dropna().astype(str).str.strip().replace("", pd.NA).dropna().nunique())


def best_classification_from(features: pd.DataFrame) -> str:
    if features.empty or "classification" not in features.columns:
        return ""
    order = {
        SYSTEMATIC_TAKER_CANDIDATE: 0,
        MARKET_MAKER_LIKE: 1,
        "NOISY_ACTIVE": 2,
        "DIRECTIONAL_HOLDER": 3,
        "UNKNOWN": 4,
        LOW_SAMPLE: 5,
        NO_TRADES_FOUND: 6,
    }
    scored = features.copy()
    scored["_score"] = numeric(scored, "systematic_behavior_score")
    scored["_rank"] = scored["classification"].astype(str).map(order).fillna(9)
    row = scored.sort_values(["_rank", "_score"], ascending=[True, False]).head(1)
    return str(row.iloc[0].get("classification", "")) if not row.empty else ""


def first_last_timestamp(*frames: pd.DataFrame) -> tuple[str, str]:
    values: list[pd.Timestamp] = []
    for frame in frames:
        if frame.empty:
            continue
        for column in ["timestamp", "first_trade_ts", "last_trade_ts"]:
            if column not in frame.columns:
                continue
            parsed = pd.to_datetime(frame[column], errors="coerce", utc=True).dropna()
            values.extend(parsed.tolist())
    if not values:
        return "", ""
    values = sorted(values)
    return values[0].isoformat(), values[-1].isoformat()


def active_duration_seconds(first_ts: str, last_ts: str) -> float:
    if not first_ts or not last_ts:
        return 0.0
    first = pd.to_datetime(first_ts, errors="coerce", utc=True)
    last = pd.to_datetime(last_ts, errors="coerce", utc=True)
    if pd.isna(first) or pd.isna(last):
        return 0.0
    return max(0.0, float((last - first).total_seconds()))


def safe_condition_short(condition_id: str) -> str:
    clean = "".join(ch for ch in str(condition_id) if ch.isalnum())
    return clean[:12] or "condition"


def utc_timestamp_for_path() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def join_warnings(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return ";".join(str(item) for item in value)
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
