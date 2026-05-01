"""CLI entrypoint.

Works with Typer when installed; falls back to argparse for dependency-light smoke tests.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from pm_sports.backtesting.reports import markdown_report
from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy as CLOBRetryPolicy
from pm_sports.clients.polymarket_gamma import PolymarketGammaClient, RetryPolicy as GammaRetryPolicy
from pm_sports.config import EffectiveConfig, load_effective_config
from pm_sports.data.market_universe import (
    NO_FOOTBALL_MARKETS_MESSAGE,
    collect_market_universe,
    filters_applied_from_config,
    load_latest_market_universe,
    market_collection_summary,
    save_market_universe,
    universe_profile_from_config,
)
from pm_sports.data.loaders import load_external_odds_csv, save_external_odds_rows
from pm_sports.data.orderbook_store import (
    collect_orderbook_snapshots,
    load_latest_orderbook_snapshots,
    orderbook_collection_summary,
    save_orderbook_snapshots,
)
from pm_sports.research.market_quality import generate_market_quality_report
from pm_sports.research.external_fair_value import build_external_fair_value_rows, save_external_fair_value_report
from pm_sports.research.football_matching import load_team_aliases, match_polymarket_to_external, save_matching_report, save_positive_matches_review
from pm_sports.research.football_odds_template import build_football_odds_template_rows, save_football_odds_template
from pm_sports.research.football_odds_validation import validate_football_odds_csv
from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, PriceLevel
from pm_sports.strategies.external_fair_value import ExternalFairValueStrategy

try:  # Optional rich CLI dependency.
    import typer

    app: Any = typer.Typer(help="Polymarket sports research CLI: read-only data, backtests, and safe paper trading.")
except Exception:  # pragma: no cover - exercised by integration smoke in minimal env
    typer = None
    app = None


def _mock_books() -> list[OrderBookSnapshot]:
    return [
        OrderBookSnapshot(
            market_id="mock-game",
            token_id="home_yes",
            bids=[PriceLevel(0.49, 100)],
            asks=[PriceLevel(0.50, 100)],
        ),
        OrderBookSnapshot(
            market_id="mock-game",
            token_id="away_yes",
            bids=[PriceLevel(0.46, 100)],
            asks=[PriceLevel(0.48, 100)],
        ),
    ]


def _broker_from_config(config: EffectiveConfig):
    from pm_sports.execution.paper_broker import PaperBroker
    from pm_sports.execution.risk import RiskLimits

    return PaperBroker(
        starting_cash=config.initial_cash,
        fee_rate=config.fee_rate_default,
        risk_limits=RiskLimits(
            max_order_notional=config.max_notional_per_trade,
            max_position_notional=config.max_position_per_market,
            max_total_exposure=config.max_total_exposure,
            allow_short=config.allow_shorting,
        ),
        allow_partial_fills=config.allow_partial_fills,
    )


def _engine_from_config(config: EffectiveConfig):
    from pm_sports.backtesting.engine import BacktestEngine

    return BacktestEngine(
        broker=_broker_from_config(config),
        max_spread=config.max_spread,
        min_edge=config.min_edge_net,
        min_liquidity=config.min_liquidity,
        effective_config=config.to_dict(),
        config_hash=config.config_hash,
    )


def run_smoke_test() -> str:
    """Mock-only smoke test. Does not touch internet or real Polymarket endpoints."""
    config = load_effective_config()
    books = _mock_books()
    odds = [
        ExternalOddsSnapshot(
            event_id="mock-game",
            bookmaker="mockbook",
            sport="football",
            market="moneyline",
            selections={"home": 1.80, "away": 2.20},
            odds_format="decimal",
        )
    ]
    strategy = ExternalFairValueStrategy(edge_threshold=config.min_edge_net, max_size=5)
    engine = _engine_from_config(config)
    result = engine.run(strategy, snapshots=[books, books], external_odds=odds, strict=config.strict_backtest)
    return markdown_report(result)


def collect_markets(
    limit: int | None = None,
    *,
    market_limit: int | None = None,
    universe_profile: str | None = None,
    sports_only: bool | None = None,
    football_only: bool | None = None,
    min_liquidity: float | None = None,
    min_volume_24h: float | None = None,
    live: bool = True,
) -> str:
    """Collect active public Gamma markets/events and persist normalized universe."""
    effective_market_limit = market_limit if market_limit is not None else limit
    base_config = load_effective_config()
    config = _config_with_collection_overrides(
        base_config,
        market_limit=effective_market_limit,
        universe_profile=universe_profile,
        sports_only=sports_only,
        football_only=football_only,
        min_liquidity=min_liquidity,
        min_volume_24h=min_volume_24h,
    )
    params = _collection_parameters(config, market_limit=effective_market_limit, universe_profile=universe_profile, sports_only=sports_only, football_only=football_only, min_liquidity=min_liquidity, min_volume_24h=min_volume_24h)
    if not live:
        return "Dry run: collect-markets would fetch public Gamma events/markets only; no auth/no trading."
    client = PolymarketGammaClient(
        config.gamma_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=GammaRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )
    markets, meta = collect_market_universe(client, config)
    _enrich_run_meta(meta, command="collect-markets", parameters=params)
    paths = save_market_universe(markets, meta, config.resolved_data_dir())
    return market_collection_summary(markets, meta, paths)


def collect_orderbooks(
    limit: int | None = None,
    *,
    market_limit: int | None = None,
    orderbook_limit: int | None = None,
    universe_profile: str | None = None,
    sports_only: bool | None = None,
    football_only: bool | None = None,
    min_liquidity: float | None = None,
    min_volume_24h: float | None = None,
) -> str:
    """Collect public read-only CLOB /book snapshots for stored normalized markets."""
    effective_orderbook_limit = orderbook_limit if orderbook_limit is not None else limit
    config = _config_with_collection_overrides(
        load_effective_config(),
        market_limit=market_limit,
        orderbook_limit=effective_orderbook_limit,
        universe_profile=universe_profile,
        sports_only=sports_only,
        football_only=football_only,
        min_liquidity=min_liquidity,
        min_volume_24h=min_volume_24h,
    )
    profile = universe_profile_from_config(config)
    markets = load_latest_market_universe(config.resolved_data_dir(), universe_profile=profile)
    if market_limit is not None:
        markets = markets[: max(1, int(market_limit))]
    if not markets:
        if config.data_collection_football_only:
            return f"No stored football markets found. {NO_FOOTBALL_MARKETS_MESSAGE}. Run collect-markets --football-only first. No CLOB calls were made."
        return "No stored markets found. Run collect-markets first. No CLOB calls were made."
    client = CLOBReadOnlyClient(
        config.clob_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=CLOBRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )
    snapshots, meta = collect_orderbook_snapshots(client, markets, config, limit=effective_orderbook_limit)
    _enrich_run_meta(
        meta,
        command="collect-orderbooks",
        parameters=_collection_parameters(config, market_limit=market_limit, orderbook_limit=effective_orderbook_limit, universe_profile=universe_profile, sports_only=sports_only, football_only=football_only, min_liquidity=min_liquidity, min_volume_24h=min_volume_24h),
    )
    paths = save_orderbook_snapshots(snapshots, meta, config.resolved_data_dir())
    return orderbook_collection_summary(snapshots, meta, paths)


def market_quality(*, football_only: bool | None = None, universe_profile: str | None = None) -> str:
    """Generate CSV/Markdown market quality report from latest stored markets/books."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile=universe_profile, football_only=football_only)
    data_dir = config.resolved_data_dir()
    profile = universe_profile_from_config(config)
    markets = load_latest_market_universe(data_dir, universe_profile=profile)
    snapshots = load_latest_orderbook_snapshots(data_dir, universe_profile=profile)
    paths = generate_market_quality_report(markets, snapshots, config, data_dir=data_dir, football_only=config.data_collection_football_only, universe_profile=profile)
    football_count = sum(1 for market in markets if market.get("sport") == "football")
    return "\n".join(
        [
            "# Market quality",
            f"universe_profile: `{profile}`",
            f"markets: {len(markets)}",
            f"football_markets: {football_count}",
            f"snapshots: {len(snapshots)}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}"] if config.data_collection_football_only and football_count == 0 else []),
            *[f"{name}: {path}" for name, path in paths.items()],
        ]
    )


def real_data_smoke_test(
    market_limit: int = 50,
    orderbook_limit: int = 10,
    *,
    universe_profile: str | None = None,
    sports_only: bool | None = None,
    football_only: bool | None = None,
    min_liquidity: float | None = None,
    min_volume_24h: float | None = None,
) -> str:
    """Small real-data read-only smoke: Gamma events + public CLOB books + quality report."""
    base_config = load_effective_config()
    capped_market_limit = max(1, min(market_limit, 50))
    capped_orderbook_limit = max(1, min(orderbook_limit, 20))
    config = _config_with_collection_overrides(
        replace(
            base_config,
            data_collection_market_limit=capped_market_limit,
            data_collection_clob_snapshot_limit=capped_orderbook_limit,
            data_collection_require_enable_order_book=True,
        ),
        universe_profile=universe_profile,
        sports_only=sports_only,
        football_only=football_only,
        min_liquidity=min_liquidity,
        min_volume_24h=min_volume_24h,
    )
    data_dir = config.resolved_data_dir()
    gamma = PolymarketGammaClient(
        config.gamma_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=GammaRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )
    markets, market_meta = collect_market_universe(gamma, config)
    profile = universe_profile_from_config(config)
    smoke_params = _collection_parameters(config, market_limit=capped_market_limit, orderbook_limit=capped_orderbook_limit, universe_profile=universe_profile, sports_only=sports_only, football_only=football_only, min_liquidity=min_liquidity, min_volume_24h=min_volume_24h)
    _enrich_run_meta(market_meta, command="real-data-smoke-test", parameters=smoke_params)
    market_paths = save_market_universe(markets, market_meta, data_dir)

    clob = CLOBReadOnlyClient(
        config.clob_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=CLOBRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )
    snapshots, orderbook_meta = collect_orderbook_snapshots(clob, markets, config, limit=config.data_collection_clob_snapshot_limit)
    _enrich_run_meta(orderbook_meta, command="real-data-smoke-test", parameters=smoke_params)
    orderbook_paths = save_orderbook_snapshots(snapshots, orderbook_meta, data_dir)
    report_paths = generate_market_quality_report(markets, snapshots, config, market_meta=market_meta, orderbook_meta=orderbook_meta, data_dir=data_dir, football_only=config.data_collection_football_only, universe_profile=profile)

    return "\n".join(
        [
            "# Real data smoke test (read-only)",
            f"config_hash: `{config.config_hash}`",
            f"universe_profile: `{profile}`",
            f"markets_saved: {len(markets)}",
            f"football_markets: {sum(1 for market in markets if market.get('sport') == 'football')}",
            f"tokens_queried: {len(snapshots)}",
            f"valid_books: {sum(1 for snap in snapshots if snap.get('has_bid') and snap.get('has_ask'))}",
            f"market_errors: {len(market_meta.get('errors', []))}",
            f"orderbook_errors: {len(orderbook_meta.get('errors', []))}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}"] if config.data_collection_football_only and not markets else []),
            "",
            "## Paths",
            *[f"- markets.{name}: `{path}`" for name, path in market_paths.items()],
            *[f"- orderbooks.{name}: `{path}`" for name, path in orderbook_paths.items()],
            *[f"- quality.{name}: `{path}`" for name, path in report_paths.items()],
            "",
            "Safety: public Gamma/CLOB market-data endpoints only; no auth headers, no keys, no wallet, no orders.",
        ]
    )


def backtest() -> str:
    return run_smoke_test()


def paper() -> str:
    config = load_effective_config()
    return (
        "Paper runner is mock-safe only; real trading endpoints, wallets, and keys are intentionally unsupported. "
        f"effective_config_hash={config.config_hash}"
    )


def report() -> str:
    return run_smoke_test()


def _config_with_optional_market_limit(config: EffectiveConfig, limit: int | None) -> EffectiveConfig:
    if limit is None:
        return config
    return replace(config, data_collection_market_limit=max(1, int(limit)))


def _config_with_optional_orderbook_limit(config: EffectiveConfig, limit: int | None) -> EffectiveConfig:
    if limit is None:
        return config
    return replace(config, data_collection_clob_snapshot_limit=max(1, int(limit)))


def _config_with_collection_overrides(
    config: EffectiveConfig,
    *,
    market_limit: int | None = None,
    orderbook_limit: int | None = None,
    universe_profile: str | None = None,
    sports_only: bool | None = None,
    football_only: bool | None = None,
    min_liquidity: float | None = None,
    min_volume_24h: float | None = None,
) -> EffectiveConfig:
    updates: dict[str, Any] = {}
    if universe_profile is not None:
        profile = str(universe_profile).strip()
        if profile not in {"sports_all", "football_only", "high_liquidity_sports", "candidate_research"}:
            raise ValueError(f"unknown universe_profile: {universe_profile}")
        updates["data_collection_universe_profile"] = profile
        if profile == "football_only":
            updates["data_collection_football_only"] = True
            updates["data_collection_sports_only"] = True
        elif profile in {"sports_all", "high_liquidity_sports", "candidate_research"}:
            updates["data_collection_sports_only"] = True
            if profile != "football_only":
                updates.setdefault("data_collection_football_only", False)
    if market_limit is not None:
        updates["data_collection_market_limit"] = max(1, int(market_limit))
    if orderbook_limit is not None:
        updates["data_collection_clob_snapshot_limit"] = max(1, int(orderbook_limit))
    if sports_only is not None:
        updates["data_collection_sports_only"] = bool(sports_only)
    if football_only is not None:
        updates["data_collection_football_only"] = bool(football_only)
        if football_only:
            updates["data_collection_sports_only"] = True
    if min_liquidity is not None:
        updates["data_collection_min_liquidity"] = float(min_liquidity)
    if min_volume_24h is not None:
        updates["data_collection_min_volume_24h"] = float(min_volume_24h)
    if updates.get("data_collection_universe_profile") == "high_liquidity_sports":
        updates.setdefault("data_collection_min_liquidity", max(config.data_collection_min_liquidity, 100.0))
        updates.setdefault("data_collection_min_volume_24h", max(config.data_collection_min_volume_24h, 100.0))
    if updates.get("data_collection_universe_profile") == "candidate_research":
        updates.setdefault("data_collection_require_enable_order_book", True)
    return replace(config, **updates) if updates else config


def _collection_parameters(config: EffectiveConfig, **overrides: Any) -> dict[str, Any]:
    return {
        "universe_profile": universe_profile_from_config(config),
        "sports_only": config.data_collection_sports_only,
        "football_only": config.data_collection_football_only,
        "market_limit": config.data_collection_market_limit,
        "orderbook_limit": config.data_collection_clob_snapshot_limit,
        "min_liquidity": config.data_collection_min_liquidity,
        "min_volume_24h": config.data_collection_min_volume_24h,
        "require_enable_order_book": config.data_collection_require_enable_order_book,
        "filters_applied": filters_applied_from_config(config),
        "cli_overrides": {key: value for key, value in overrides.items() if value is not None},
    }


def _enrich_run_meta(meta: dict[str, Any], *, command: str, parameters: dict[str, Any]) -> None:
    meta["command"] = command
    meta["parameters"] = parameters
    meta.setdefault("universe_profile", parameters.get("universe_profile"))
    meta.setdefault("filters_applied", parameters.get("filters_applied", {}))


def load_odds_csv(odds_csv: str | Path) -> str:
    """Load/de-vig local external odds CSV and persist processed rows."""
    config = load_effective_config()
    rows = load_external_odds_csv(odds_csv)
    paths = save_external_odds_rows(rows, config.resolved_data_dir(), config, source_csv=odds_csv, command="load-odds-csv", parameters={"odds_csv": str(odds_csv)})
    warnings = sum(1 for row in rows if row.get("warning"))
    valid_groups = len({tuple(row.get(key) for key in ("event_id_external", "bookmaker", "market_type", "line", "period")) for row in rows if row.get("valid_market_group")})
    return "\n".join(
        [
            "# External odds CSV",
            f"rows_loaded: {len(rows)}",
            f"valid_groups: {valid_groups}",
            f"rows_with_warnings: {warnings}",
            *[f"{name}: {path}" for name, path in paths.items()],
            "Safety: local CSV only; no paid provider/API was called.",
        ]
    )


def football_odds_template(
    *,
    market_limit: int = 100,
    orderbook_limit: int = 50,
    output: str | Path | None = None,
) -> str:
    """Refresh football universe/books read-only and generate a manual odds CSV template."""
    config = _config_with_collection_overrides(
        load_effective_config(),
        market_limit=market_limit,
        orderbook_limit=orderbook_limit,
        universe_profile="football_only",
        football_only=True,
        sports_only=True,
    )
    data_dir = config.resolved_data_dir()
    params = _collection_parameters(config, market_limit=market_limit, orderbook_limit=orderbook_limit, universe_profile="football_only", football_only=True, sports_only=True)
    gamma = PolymarketGammaClient(
        config.gamma_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=GammaRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )
    markets, market_meta = collect_market_universe(gamma, config)
    _enrich_run_meta(market_meta, command="football-odds-template", parameters=params)
    market_paths = save_market_universe(markets, market_meta, data_dir)
    clob = CLOBReadOnlyClient(
        config.clob_base_url,
        timeout=config.data_collection_request_timeout_seconds,
        retry_policy=CLOBRetryPolicy(config.data_collection_max_retries, config.data_collection_retry_backoff_seconds),
    )
    snapshots, orderbook_meta = collect_orderbook_snapshots(clob, markets, config, limit=config.data_collection_clob_snapshot_limit)
    _enrich_run_meta(orderbook_meta, command="football-odds-template", parameters=params)
    orderbook_paths = save_orderbook_snapshots(snapshots, orderbook_meta, data_dir)
    rows, template_meta = build_football_odds_template_rows(markets, snapshots, config)
    paths = save_football_odds_template(rows, template_meta, config, data_dir, output=output, command="football-odds-template", parameters=params)
    return "\n".join(
        [
            "# Football odds template",
            f"config_hash: `{config.config_hash}`",
            f"markets_considered: {template_meta['markets_considered']}",
            f"football_markets: {sum(1 for market in markets if market.get('sport') == 'football')}",
            f"orderbook_snapshots: {len(snapshots)}",
            f"candidate_exported: {template_meta['candidate_exported']}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}"] if not markets else []),
            "",
            "## Paths",
            *[f"- markets.{name}: `{path}`" for name, path in market_paths.items()],
            *[f"- orderbooks.{name}: `{path}`" for name, path in orderbook_paths.items()],
            *[f"- template.{name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: public/read-only data + local CSV template only; no auth, no orders, no wallet, no keys.",
        ]
    )


def validate_football_odds_csv_cli(odds_csv: str | Path) -> str:
    """Validate a local football odds CSV and write processed/report artifacts."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    rows, summary, paths = validate_football_odds_csv(
        odds_csv,
        config,
        config.resolved_data_dir(),
        command="validate-football-odds-csv",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
    )
    return "\n".join(
        [
            "# Validate football odds CSV",
            f"valid: {summary['valid']}",
            f"rows: {summary['rows']}",
            f"groups: {summary['groups']}",
            f"valid_groups: {summary['valid_groups']}",
            f"invalid_rows: {summary['invalid_rows']}",
            f"warnings: {summary['warning_counts']}",
            *[f"{name}: {path}" for name, path in paths.items()],
            *([] if summary["valid"] else ["Invalid CSV: matching/fair-value did not proceed."]),
            "Safety: local CSV validation only; no matching/trading/order execution.",
        ]
    )


def match_odds(
    odds_csv: str | Path,
    *,
    markets_path: str | Path | None = None,
    orderbooks_path: str | Path | None = None,
    universe_profile: str = "football_only",
) -> str:
    """Match stored football PM markets to local external odds CSV."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile=universe_profile)
    data_dir = config.resolved_data_dir()
    markets = _load_markets_for_cli(data_dir, universe_profile=universe_profile, markets_path=markets_path)
    external_rows = load_external_odds_csv(odds_csv)
    aliases = load_team_aliases()
    result = match_polymarket_to_external(markets, external_rows, aliases=aliases)
    paths = save_matching_report(
        result,
        config,
        data_dir,
        universe_profile=universe_profile,
        command="match-odds",
        parameters={"odds_csv": str(odds_csv), "markets_path": str(markets_path) if markets_path else None, "orderbooks_path": str(orderbooks_path) if orderbooks_path else None, "universe_profile": universe_profile},
        external_rows_count=len(external_rows),
        polymarket_markets_count=sum(1 for market in markets if market.get("sport") == "football"),
    )
    return "\n".join(
        [
            "# Football odds matching",
            f"external_rows: {len(external_rows)}",
            f"pm_football_markets: {sum(1 for market in markets if market.get('sport') == 'football')}",
            f"matched: {len(result['matched'])}",
            f"ambiguous: {len(result['ambiguous_matches'])}",
            f"unmatched_pm: {len(result['unmatched_polymarket'])}",
            f"unmatched_external: {len(result['unmatched_external'])}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}"] if not markets else []),
            *[f"{name}: {path}" for name, path in paths.items()],
        ]
    )


def external_fair_value_report(
    odds_csv: str | Path,
    *,
    markets_path: str | Path | None = None,
    orderbooks_path: str | Path | None = None,
    universe_profile: str = "football_only",
) -> str:
    """Generate external fair value research table from stored football data."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile=universe_profile)
    data_dir = config.resolved_data_dir()
    markets = _load_markets_for_cli(data_dir, universe_profile=universe_profile, markets_path=markets_path)
    snapshots = _load_orderbooks_for_cli(data_dir, universe_profile=universe_profile, orderbooks_path=orderbooks_path)
    external_rows = load_external_odds_csv(odds_csv)
    aliases = load_team_aliases()
    match_result = match_polymarket_to_external(markets, external_rows, aliases=aliases)
    rows, match_result = build_external_fair_value_rows(markets, snapshots, external_rows, config, match_result=match_result, aliases=aliases)
    paths = save_external_fair_value_report(
        rows,
        match_result,
        config,
        data_dir,
        universe_profile=universe_profile,
        command="external-fair-value-report",
        parameters={"odds_csv": str(odds_csv), "markets_path": str(markets_path) if markets_path else None, "orderbooks_path": str(orderbooks_path) if orderbooks_path else None, "universe_profile": universe_profile},
    )
    return _fair_value_summary(rows, match_result, paths, no_markets=not markets)


def football_fair_value(odds_csv: str | Path = "data/examples/external_odds_football_example.csv") -> str:
    """Combined local odds load + conservative match + fair value report. No trades."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only")
    data_dir = config.resolved_data_dir()
    external_rows, validation_summary, validation_paths = validate_football_odds_csv(
        odds_csv,
        config,
        data_dir,
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
    )
    markets = load_latest_market_universe(data_dir, universe_profile="football_only")
    snapshots = load_latest_orderbook_snapshots(data_dir, universe_profile="football_only")
    if not validation_summary["valid"]:
        return "\n".join(
            [
                "# Football fair value (research-only)",
                f"external_rows: {len(external_rows)}",
                f"validation_valid: {validation_summary['valid']}",
                "matching_skipped: true",
                "fair_value_rows: 0",
                "candidates: 0",
                *[f"- validation.{name}: `{path}`" for name, path in validation_paths.items()],
                "Invalid CSV: matching/fair-value did not proceed.",
                "No usar candidates sin revisión manual previa.",
                "Safety: research-only; no paper trades, no live trades, no orders, no wallet, no keys.",
            ]
        )
    aliases = load_team_aliases()
    match_result = match_polymarket_to_external(markets, external_rows, aliases=aliases)
    match_paths = save_matching_report(
        match_result,
        config,
        data_dir,
        universe_profile="football_only",
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
        external_rows_count=len(external_rows),
        polymarket_markets_count=sum(1 for market in markets if market.get("sport") == "football"),
    )
    review_paths = save_positive_matches_review(
        match_result,
        config,
        data_dir,
        universe_profile="football_only",
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
    )
    rows, match_result = build_external_fair_value_rows(markets, snapshots, external_rows, config, match_result=match_result, aliases=aliases)
    fair_paths = save_external_fair_value_report(
        rows,
        match_result,
        config,
        data_dir,
        universe_profile="football_only",
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
    )
    return "\n".join(
        [
            "# Football fair value (research-only)",
            f"external_rows: {len(external_rows)}",
            f"validation_valid: {validation_summary['valid']}",
            f"pm_football_markets: {sum(1 for market in markets if market.get('sport') == 'football')}",
            f"orderbook_snapshots: {len(snapshots)}",
            f"matched: {len(match_result['matched'])}",
            f"high_confidence_matches: {sum(1 for item in match_result['matched'] if item.get('decision') == 'MATCH_HIGH_CONFIDENCE')}",
            f"ambiguous: {len(match_result['ambiguous_matches'])}",
            f"fair_value_rows: {len(rows)}",
            f"candidates: {sum(1 for row in rows if row.get('candidate'))}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}; no matches/candidates generated."] if not markets else []),
            "",
            "## Odds validation paths",
            *[f"- validation.{name}: `{path}`" for name, path in validation_paths.items()],
            "## Matching paths",
            *[f"- matching.{name}: `{path}`" for name, path in match_paths.items()],
            "## Manual review paths",
            *[f"- manual_review.{name}: `{path}`" for name, path in review_paths.items()],
            "## Fair value paths",
            *[f"- fair_value.{name}: `{path}`" for name, path in fair_paths.items()],
            "",
            "No usar candidates sin revisión manual previa.",
            "Safety: research-only; no paper trades, no live trades, no orders, no wallet, no keys.",
        ]
    )


def _fair_value_summary(rows: list[dict[str, Any]], match_result: dict[str, list[dict[str, Any]]], paths: dict[str, Path], *, no_markets: bool) -> str:
    return "\n".join(
        [
            "# External fair value football report",
            f"rows: {len(rows)}",
            f"matched: {len(match_result['matched'])}",
            f"ambiguous: {len(match_result['ambiguous_matches'])}",
            f"candidates: {sum(1 for row in rows if row.get('candidate'))}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}; no matches/candidates generated."] if no_markets else []),
            *[f"{name}: {path}" for name, path in paths.items()],
            "Safety: research-only; no paper trades, no live trades, no orders, no wallet, no keys.",
        ]
    )


def _load_markets_for_cli(data_dir: Path, *, universe_profile: str, markets_path: str | Path | None) -> list[dict[str, Any]]:
    if markets_path:
        return _load_records_from_path(markets_path)
    return load_latest_market_universe(data_dir, universe_profile=universe_profile)


def _load_orderbooks_for_cli(data_dir: Path, *, universe_profile: str, orderbooks_path: str | Path | None) -> list[dict[str, Any]]:
    if orderbooks_path:
        return _load_records_from_path(orderbooks_path)
    return load_latest_orderbook_snapshots(data_dir, universe_profile=universe_profile)


def _load_records_from_path(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"artifact not found: {source}")
    if source.suffix == ".jsonl":
        return [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    if source.suffix == ".json":
        payload = json.loads(source.read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else [payload]
    if source.suffix == ".csv":
        with source.open("r", encoding="utf-8", newline="") as handle:
            return [_coerce_cli_csv_record(row) for row in csv.DictReader(handle)]
    raise ValueError(f"unsupported artifact extension for {source}")


def _coerce_cli_csv_record(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for key in ("clobTokenIds", "outcomes", "outcomePrices", "bids", "asks", "tags"):
        value = result.get(key)
        if isinstance(value, str) and value.strip().startswith(("[", "{")):
            try:
                result[key] = json.loads(value)
            except json.JSONDecodeError:
                pass
    for key in ("best_bid", "best_ask", "mid", "spread", "spread_pct", "depth_top", "liquidity", "volume_24h"):
        if result.get(key) not in (None, ""):
            try:
                result[key] = float(result[key])
            except (TypeError, ValueError):
                pass
    for key in ("enable_order_book", "has_bid", "has_ask", "zero_depth"):
        if key in result:
            result[key] = str(result[key]).lower() in {"true", "1", "yes"}
    return result


if typer is not None:

    @app.command("collect-markets")
    def typer_collect_markets(
        market_limit: int | None = typer.Option(None, "--market-limit", "--limit"),
        universe_profile: str | None = typer.Option(None, "--universe-profile"),
        sports_only: bool | None = typer.Option(None, "--sports-only/--no-sports-only"),
        football_only: bool | None = typer.Option(None, "--football-only/--no-football-only"),
        min_liquidity: float | None = typer.Option(None, "--min-liquidity"),
        min_volume_24h: float | None = typer.Option(None, "--min-volume-24h"),
        dry_run: bool = False,
    ) -> None:
        typer.echo(
            collect_markets(
                market_limit=market_limit,
                universe_profile=universe_profile,
                sports_only=sports_only,
                football_only=football_only,
                min_liquidity=min_liquidity,
                min_volume_24h=min_volume_24h,
                live=not dry_run,
            )
        )

    @app.command("collect-orderbooks")
    def typer_collect_orderbooks(
        market_limit: int | None = typer.Option(None, "--market-limit"),
        orderbook_limit: int | None = typer.Option(None, "--orderbook-limit", "--limit"),
        universe_profile: str | None = typer.Option(None, "--universe-profile"),
        sports_only: bool | None = typer.Option(None, "--sports-only/--no-sports-only"),
        football_only: bool | None = typer.Option(None, "--football-only/--no-football-only"),
        min_liquidity: float | None = typer.Option(None, "--min-liquidity"),
        min_volume_24h: float | None = typer.Option(None, "--min-volume-24h"),
    ) -> None:
        typer.echo(
            collect_orderbooks(
                market_limit=market_limit,
                orderbook_limit=orderbook_limit,
                universe_profile=universe_profile,
                sports_only=sports_only,
                football_only=football_only,
                min_liquidity=min_liquidity,
                min_volume_24h=min_volume_24h,
            )
        )

    @app.command("market-quality")
    def typer_market_quality(
        football_only: bool | None = typer.Option(None, "--football-only/--no-football-only"),
        universe_profile: str | None = typer.Option(None, "--universe-profile"),
    ) -> None:
        typer.echo(market_quality(football_only=football_only, universe_profile=universe_profile))

    @app.command("real-data-smoke-test")
    def typer_real_data_smoke_test(
        market_limit: int = 50,
        orderbook_limit: int = 10,
        universe_profile: str | None = typer.Option(None, "--universe-profile"),
        sports_only: bool | None = typer.Option(None, "--sports-only/--no-sports-only"),
        football_only: bool | None = typer.Option(None, "--football-only/--no-football-only"),
        min_liquidity: float | None = typer.Option(None, "--min-liquidity"),
        min_volume_24h: float | None = typer.Option(None, "--min-volume-24h"),
    ) -> None:
        typer.echo(
            real_data_smoke_test(
                market_limit=market_limit,
                orderbook_limit=orderbook_limit,
                universe_profile=universe_profile,
                sports_only=sports_only,
                football_only=football_only,
                min_liquidity=min_liquidity,
                min_volume_24h=min_volume_24h,
            )
        )

    @app.command("backtest")
    def typer_backtest() -> None:
        typer.echo(backtest())

    @app.command("paper")
    def typer_paper() -> None:
        typer.echo(paper())

    @app.command("report")
    def typer_report() -> None:
        typer.echo(report())

    @app.command("smoke-test")
    def typer_smoke_test() -> None:
        typer.echo(run_smoke_test())

    @app.command("load-odds-csv")
    def typer_load_odds_csv(odds_csv: Path = typer.Option(..., "--odds-csv")) -> None:
        typer.echo(load_odds_csv(odds_csv))

    @app.command("football-odds-template")
    def typer_football_odds_template(
        market_limit: int = typer.Option(100, "--market-limit"),
        orderbook_limit: int = typer.Option(50, "--orderbook-limit"),
        output: Path | None = typer.Option(None, "--output"),
    ) -> None:
        typer.echo(football_odds_template(market_limit=market_limit, orderbook_limit=orderbook_limit, output=output))

    @app.command("validate-football-odds-csv")
    def typer_validate_football_odds_csv(odds_csv: Path = typer.Option(..., "--odds-csv")) -> None:
        typer.echo(validate_football_odds_csv_cli(odds_csv))

    @app.command("match-odds")
    def typer_match_odds(
        odds_csv: Path = typer.Option(..., "--odds-csv"),
        markets_path: Path | None = typer.Option(None, "--markets-path"),
        orderbooks_path: Path | None = typer.Option(None, "--orderbooks-path"),
        universe_profile: str = typer.Option("football_only", "--universe-profile"),
    ) -> None:
        typer.echo(match_odds(odds_csv, markets_path=markets_path, orderbooks_path=orderbooks_path, universe_profile=universe_profile))

    @app.command("external-fair-value-report")
    def typer_external_fair_value_report(
        odds_csv: Path = typer.Option(..., "--odds-csv"),
        markets_path: Path | None = typer.Option(None, "--markets-path"),
        orderbooks_path: Path | None = typer.Option(None, "--orderbooks-path"),
        universe_profile: str = typer.Option("football_only", "--universe-profile"),
    ) -> None:
        typer.echo(external_fair_value_report(odds_csv, markets_path=markets_path, orderbooks_path=orderbooks_path, universe_profile=universe_profile))

    @app.command("football-fair-value")
    def typer_football_fair_value(
        odds_csv: Path = typer.Option(Path("data/examples/external_odds_football_example.csv"), "--odds-csv"),
    ) -> None:
        typer.echo(football_fair_value(odds_csv))


def _fallback_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Polymarket sports research CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    p_collect = sub.add_parser("collect-markets")
    p_collect.add_argument("--limit", "--market-limit", dest="market_limit", type=int, default=None)
    p_collect.add_argument("--universe-profile", default=None)
    p_collect.add_argument("--sports-only", action=argparse.BooleanOptionalAction, default=None)
    p_collect.add_argument("--football-only", action=argparse.BooleanOptionalAction, default=None)
    p_collect.add_argument("--min-liquidity", type=float, default=None)
    p_collect.add_argument("--min-volume-24h", type=float, default=None)
    p_collect.add_argument("--dry-run", action="store_true")
    p_books = sub.add_parser("collect-orderbooks")
    p_books.add_argument("--market-limit", type=int, default=None)
    p_books.add_argument("--limit", "--orderbook-limit", dest="orderbook_limit", type=int, default=None)
    p_books.add_argument("--universe-profile", default=None)
    p_books.add_argument("--sports-only", action=argparse.BooleanOptionalAction, default=None)
    p_books.add_argument("--football-only", action=argparse.BooleanOptionalAction, default=None)
    p_books.add_argument("--min-liquidity", type=float, default=None)
    p_books.add_argument("--min-volume-24h", type=float, default=None)
    p_quality = sub.add_parser("market-quality")
    p_quality.add_argument("--football-only", action=argparse.BooleanOptionalAction, default=None)
    p_quality.add_argument("--universe-profile", default=None)
    p_real_smoke = sub.add_parser("real-data-smoke-test")
    p_real_smoke.add_argument("--market-limit", type=int, default=50)
    p_real_smoke.add_argument("--orderbook-limit", type=int, default=10)
    p_real_smoke.add_argument("--universe-profile", default=None)
    p_real_smoke.add_argument("--sports-only", action=argparse.BooleanOptionalAction, default=None)
    p_real_smoke.add_argument("--football-only", action=argparse.BooleanOptionalAction, default=None)
    p_real_smoke.add_argument("--min-liquidity", type=float, default=None)
    p_real_smoke.add_argument("--min-volume-24h", type=float, default=None)
    p_load_odds = sub.add_parser("load-odds-csv")
    p_load_odds.add_argument("--odds-csv", required=True)
    p_template = sub.add_parser("football-odds-template")
    p_template.add_argument("--market-limit", type=int, default=100)
    p_template.add_argument("--orderbook-limit", type=int, default=50)
    p_template.add_argument("--output", default=None)
    p_validate_football_odds = sub.add_parser("validate-football-odds-csv")
    p_validate_football_odds.add_argument("--odds-csv", required=True)
    p_match_odds = sub.add_parser("match-odds")
    p_match_odds.add_argument("--odds-csv", required=True)
    p_match_odds.add_argument("--markets-path", default=None)
    p_match_odds.add_argument("--orderbooks-path", default=None)
    p_match_odds.add_argument("--universe-profile", default="football_only")
    p_fair = sub.add_parser("external-fair-value-report")
    p_fair.add_argument("--odds-csv", required=True)
    p_fair.add_argument("--markets-path", default=None)
    p_fair.add_argument("--orderbooks-path", default=None)
    p_fair.add_argument("--universe-profile", default="football_only")
    p_football_fair = sub.add_parser("football-fair-value")
    p_football_fair.add_argument("--odds-csv", default="data/examples/external_odds_football_example.csv")
    sub.add_parser("backtest")
    sub.add_parser("paper")
    sub.add_parser("report")
    sub.add_parser("smoke-test")
    args = parser.parse_args(argv)
    dispatch = {
        "collect-markets": lambda: collect_markets(market_limit=args.market_limit, universe_profile=args.universe_profile, sports_only=args.sports_only, football_only=args.football_only, min_liquidity=args.min_liquidity, min_volume_24h=args.min_volume_24h, live=not args.dry_run),
        "collect-orderbooks": lambda: collect_orderbooks(market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, universe_profile=args.universe_profile, sports_only=args.sports_only, football_only=args.football_only, min_liquidity=args.min_liquidity, min_volume_24h=args.min_volume_24h),
        "market-quality": lambda: market_quality(football_only=args.football_only, universe_profile=args.universe_profile),
        "real-data-smoke-test": lambda: real_data_smoke_test(market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, universe_profile=args.universe_profile, sports_only=args.sports_only, football_only=args.football_only, min_liquidity=args.min_liquidity, min_volume_24h=args.min_volume_24h),
        "load-odds-csv": lambda: load_odds_csv(args.odds_csv),
        "football-odds-template": lambda: football_odds_template(market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, output=args.output),
        "validate-football-odds-csv": lambda: validate_football_odds_csv_cli(args.odds_csv),
        "match-odds": lambda: match_odds(args.odds_csv, markets_path=args.markets_path, orderbooks_path=args.orderbooks_path, universe_profile=args.universe_profile),
        "external-fair-value-report": lambda: external_fair_value_report(args.odds_csv, markets_path=args.markets_path, orderbooks_path=args.orderbooks_path, universe_profile=args.universe_profile),
        "football-fair-value": lambda: football_fair_value(args.odds_csv),
        "backtest": backtest,
        "paper": paper,
        "report": report,
        "smoke-test": run_smoke_test,
    }
    print(dispatch[args.command]())
    return 0


def main(argv: list[str] | None = None) -> int:
    if typer is not None:
        # Typer owns argument parsing and exits via Click. Only fallback returns int.
        app(args=argv)
        return 0
    return _fallback_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
