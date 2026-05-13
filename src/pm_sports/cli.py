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
from pm_sports.config_secrets import is_secret_loaded, load_local_env_if_present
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
from pm_sports.research.multi_league_expansion import collect_football_odds_multi as collect_football_odds_multi_flow, list_odds_sports as list_odds_sports_flow, run_provider_real_lifecycle_multi
from pm_sports.research.multi_league_repeated_research import run_multi_league_repeated_research
from pm_sports.research.external_fair_value import build_external_fair_value_rows, fair_value_metrics, load_review_csv, prepare_candidate_review_csv, save_external_fair_value_report
from pm_sports.research.football_candidate_audit import audit_football_candidates
from pm_sports.research.football_candidate_logger import run_football_candidate_log
from pm_sports.research.football_matching import filter_pm_markets_for_provider_matching, load_team_aliases, match_polymarket_to_external, save_matching_report, save_positive_matches_review
from pm_sports.research.football_odds_template import build_football_odds_template_rows, save_football_odds_template
from pm_sports.research.football_odds_provider_collection import MissingOddsAPIKeyError, collect_football_odds as collect_football_odds_provider
from pm_sports.research.football_odds_provider_coverage import generate_football_odds_coverage
from pm_sports.research.football_odds_validation import validate_football_odds_csv
from pm_sports.research.football_provider_matching_diagnostics import build_diagnostics_report
from pm_sports.research.polymarket_ws_stream import run_polymarket_ws_stream
from pm_sports.research.provider_real_lifecycle import run_provider_real_lifecycle
from pm_sports.schemas import ExternalOddsSnapshot, OrderBookSnapshot, PriceLevel
from pm_sports.strategies.external_fair_value import ExternalFairValueStrategy

from pm_sports.research.esports.esports_provider_discovery import discover_esports_sports
from pm_sports.research.esports.esports_universe import collect_esports_markets_and_orderbooks
from pm_sports.research.esports.esports_odds_collection import collect_esports_odds
from pm_sports.research.esports.esports_matching import load_esports_aliases, match_esports_markets
from pm_sports.research.esports.esports_fair_value import build_esports_fair_value_rows, save_esports_fair_value_report
from pm_sports.research.esports.esports_provider_alternatives import provider_options_rows, provider_options_markdown
from pm_sports.research.esports.esports_odds_template import build_esports_odds_template_rows, save_esports_odds_template
from pm_sports.research.esports.esports_reports import write_report_bundle, markdown_table
from pm_sports.research.esports.esports_provider_auto import evaluate_providers, collect_esports_odds_auto, provider_overlap, esports_provider_lifecycle_auto, split_csv
from pm_sports.research.near_certain import run_near_certain_loop, run_near_certain_scan, run_near_certain_watch
from pm_sports.research.smart_wallets import SmartWalletDataError, build_systematic_wallet_features, build_wallet_profiles, collect_market_smart_wallets, run_smart_wallet_markout_analysis, write_snapshot_coverage_diagnostics, write_smart_wallet_report, write_systematic_wallet_report
from pm_sports.research.smart_wallets.markouts import load_wallet_trades_csv
from pm_sports.research.smart_wallets.price_sources import load_price_snapshots
from pm_sports.research.smart_wallets.snapshot_manifest import build_required_snapshot_manifest, write_snapshot_collection_plan, write_snapshot_manifest_bundle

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


def collect_football_odds(
    *,
    provider: str = "the_odds_api",
    sport_key: str = "soccer_epl",
    regions: str = "uk,eu",
    markets: str = "h2h,totals",
    odds_format: str = "decimal",
    bookmakers: str | None = None,
    bookmaker_priority: str | None = None,
    max_bookmakers_per_event: int | None = None,
    bookmaker_selection_mode: str | None = None,
    mock: bool = False,
) -> str:
    """Collect external football odds read-only and persist CSV-compatible rows."""
    env_file_loaded = load_local_env_if_present(Path.cwd())
    key_loaded = is_secret_loaded("THE_ODDS_API_KEY")
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    try:
        result = collect_football_odds_provider(
            provider=provider,
            sport_key=sport_key,
            regions=regions,
            markets=markets,
            odds_format=odds_format,
            bookmakers=bookmakers,
            mock=mock,
            config=config,
            bookmaker_priority=_split_cli_csv(bookmaker_priority) if bookmaker_priority else None,
            max_bookmakers_per_event=max_bookmakers_per_event,
            bookmaker_selection_mode=bookmaker_selection_mode,
        )
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = {
        "rows": len(result["rows"]),
        "warnings": len(result["warnings"]),
    }
    provider_metadata = result.get("provider_metadata") or {}
    validation = result.get("validation") or {}
    summary = validation.get("summary") or {}
    paths = result["paths"]
    validation_paths = validation.get("paths") or {}
    return "\n".join(
        [
            "# Collect football odds (read-only)",
            f"provider: {provider}",
            f"mock: {mock}",
            f"local_env_loaded: {env_file_loaded}",
            f"THE_ODDS_API_KEY loaded: {key_loaded}",
            f"provider_mode: {provider_metadata.get('provider_mode', 'mock' if mock else 'real')}",
            f"bookmaker_selection_mode: {provider_metadata.get('bookmaker_selection_mode')}",
            f"selected_bookmakers: {provider_metadata.get('selected_bookmakers')}",
            f"bookmakers_available: {provider_metadata.get('bookmakers_available')}",
            f"response_status_code: {provider_metadata.get('response_status_code')}",
            f"rate_limit_remaining: {(provider_metadata.get('response_headers_safe') or {}).get('x-requests-remaining') or (provider_metadata.get('response_headers_safe') or {}).get('x-ratelimit-remaining') or (provider_metadata.get('response_headers_safe') or {}).get('ratelimit-remaining')}",
            *[f"{key}: {value}" for key, value in metrics.items()],
            *([f"validation_valid: {summary.get('valid')}", f"validation_rows: {summary.get('rows')}", f"validation_valid_groups: {summary.get('valid_groups')}", f"validation_warnings: {summary.get('warning_counts')}"] if summary else []),
            "",
            "## Provider paths",
            *[f"- provider.{name}: `{path}`" for name, path in paths.items()],
            "",
            "## Validation paths",
            *[f"- validation.{name}: `{path}`" for name, path in validation_paths.items()],
            "",
            "Safety: external odds read-only only; no Polymarket auth, no trading, no orders, no wallet, no keys, no broker.",
        ]
    )



def list_odds_sports(provider: str = "the_odds_api", filter: str = "soccer", mock: bool = False) -> str:
    """List provider sports read-only and persist a report."""
    load_local_env_if_present(Path.cwd())
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    try:
        result = list_odds_sports_flow(provider=provider, filter_text=filter, mock=mock, config=config)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    return "\n".join([
        "# List odds sports (read-only)",
        f"provider: {provider}",
        f"mock: {mock}",
        f"sports_total: {result['metrics']['sports_total']}",
        f"sports_filtered: {result['metrics']['sports_filtered']}",
        f"active_filtered: {result['metrics']['active_filtered']}",
        f"rate_limit_remaining: {result['metrics'].get('rate_limit_remaining')}",
        "",
        "## Sports",
        _format_rows(result["rows"][:80], ["key", "title", "description", "active", "has_outrights"]),
        "",
        "## Paths",
        *[f"- {name}: `{path}`" for name, path in result["paths"].items()],
        "",
        "Safety: provider sports endpoint read-only; no trading/orders/wallet/auth Polymarket.",
    ])


def collect_football_odds_multi_cli(
    provider: str = "the_odds_api",
    sport_keys: str | None = None,
    regions: str | None = None,
    markets: str | None = None,
    odds_format: str | None = None,
    bookmaker_selection_mode: str | None = None,
    mock: bool = False,
) -> str:
    """Collect multi-league football odds read-only."""
    load_local_env_if_present(Path.cwd())
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    keys = _split_cli_csv(sport_keys) if sport_keys else config.odds_provider_football_sport_keys
    try:
        result = collect_football_odds_multi_flow(provider=provider, sport_keys=keys, regions=regions or config.odds_provider_multi_league_regions, markets=markets or config.odds_provider_multi_league_markets, odds_format=odds_format or config.odds_provider_multi_league_odds_format, bookmaker_selection_mode=bookmaker_selection_mode or config.odds_provider_multi_league_bookmaker_selection_mode, mock=mock, config=config)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = result["metrics"]
    return "\n".join([
        "# Collect football odds multi-league (read-only)",
        *[f"{k}: {v}" for k, v in metrics.items()],
        "",
        "## Sport key statuses",
        _format_rows(result["statuses"], ["sport_key", "status", "rows", "events", "groups", "valid_groups", "warnings", "rate_limit_remaining", "error"]),
        "",
        "## Paths",
        *[f"- {name}: `{path}`" for name, path in result["paths"].items()],
        *[f"- validation.{name}: `{path}`" for name, path in (result.get("validation", {}).get("paths") or {}).items()],
        "",
        "Safety: provider odds read-only; no trading/orders/wallet/auth Polymarket.",
    ])




def list_esports_odds_sports(provider: str = "the_odds_api", mock: bool = False) -> str:
    load_local_env_if_present(Path.cwd())
    config = load_effective_config()
    try:
        result = discover_esports_sports(provider=provider, config=config, mock=mock)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = result["metrics"]
    return "\n".join(["# List esports odds sports (read-only)", f"provider: {provider}", f"mock: {mock}", f"sports_total: {metrics.get('sports_total')}", f"sports_filtered: {metrics.get('sports_filtered')}", f"active_filtered: {metrics.get('active_filtered')}", f"coverage_sufficient: {metrics.get('coverage_sufficient')}", f"provider_status: {metrics.get('provider_status')}", f"rate_limit_remaining: {metrics.get('rate_limit_remaining')}", "", "## Sports", _format_rows(result["rows"][:80], ["key", "group", "title", "description", "active", "game_title"]), "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], "", "Safety: provider sports endpoint read-only; no key printed/saved, no trading/orders/wallet/auth Polymarket."])


def collect_esports_markets(market_limit: int = 500, event_limit: int = 500, orderbook_limit: int = 200, include_sports_metadata: bool = False, include_tags: bool = False, include_slug_seeds: bool = False) -> str:
    config = load_effective_config()
    result = collect_esports_markets_and_orderbooks(config=config, market_limit=market_limit, event_limit=event_limit, orderbook_limit=orderbook_limit, include_sports_metadata=include_sports_metadata, include_tags=include_tags, include_slug_seeds=include_slug_seeds)
    metrics = result["metrics"]
    return "\n".join(["# Collect esports markets (read-only)", *[f"{k}: {v}" for k, v in metrics.items()], "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], "", "Safety: public Polymarket Gamma/CLOB read-only; no auth, no user WS, no signing, no wallet, no orders."])


def esports_provider_decision(provider: str = "the_odds_api", market_limit: int = 500, event_limit: int = 500, orderbook_limit: int = 200, mock: bool = False) -> str:
    load_local_env_if_present(Path.cwd())
    config = load_effective_config()
    try:
        sports = discover_esports_sports(provider=provider, config=config, mock=mock)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    pm = collect_esports_markets_and_orderbooks(config=config, market_limit=market_limit, event_limit=event_limit, orderbook_limit=orderbook_limit, include_sports_metadata=True, include_tags=True, include_slug_seeds=True)
    pm_count = len(pm["markets"])
    provider_count = int(sports["metrics"].get("sports_filtered") or 0)
    if pm_count <= 0 and provider_count <= 0:
        decision = "PM_NO_MARKETS"
    elif pm_count > 0 and provider_count <= 0:
        decision = "READY_FOR_MANUAL_CSV_QA" if int(pm["metrics"].get("clean_supported_markets") or 0) > 0 else "PM_HAS_MARKETS_BUT_NO_PROVIDER"
    elif provider_count > 0 and pm_count <= 0:
        decision = "PROVIDER_HAS_ODDS_BUT_PM_NO_MARKETS"
    elif pm_count > 0 and provider_count > 0:
        decision = "READY_FOR_PROVIDER_ADAPTER"
    else:
        decision = "NOT_READY"
    rows = [{"provider": provider, "pm_esports_markets": pm_count, "provider_esports_sports": provider_count, "the_odds_api_status": sports["metrics"].get("provider_status", ""), "decision": decision}]
    md = "\n".join(["# Esports provider decision (research-only)", *[f"{k}: `{v}`" for k, v in rows[0].items()], "", "Safety: public/read-only discovery only; no provider odds calls beyond sports metadata; no trading/orders/wallet/auth."])
    paths = write_report_bundle(prefix="esports_provider_decision", rows=rows, markdown=md, raw_payload={"sports_paths": {k: str(v) for k, v in sports["paths"].items()}, "pm_paths": {k: str(v) for k, v in pm["paths"].items()}}, config=config, parameters={"provider": provider, "market_limit": market_limit, "event_limit": event_limit, "orderbook_limit": orderbook_limit, "mock": mock, "source_endpoints": ["The Odds API /sports read-only", "Polymarket public Gamma/CLOB read-only"]}, metrics=rows[0])
    return "\n".join([md, "", "## Paths", *[f"- {name}: `{path}`" for name, path in paths.items()]])


def esports_odds_template(market_limit: int = 500, event_limit: int = 500, orderbook_limit: int = 200, output: str | Path | None = None) -> str:
    config = load_effective_config()
    pm = collect_esports_markets_and_orderbooks(config=config, market_limit=market_limit, event_limit=event_limit, orderbook_limit=orderbook_limit, include_sports_metadata=True, include_tags=True, include_slug_seeds=True)
    rows, skipped = build_esports_odds_template_rows(pm["markets"], pm["orderbooks"])
    saved = save_esports_odds_template(rows=rows, skipped=skipped, config=config, output=output, metrics_extra={"pm_esports_markets": len(pm["markets"])})
    return "\n".join(["# Esports odds template (manual fallback)", *[f"{k}: {v}" for k, v in saved["metrics"].items()], "", "## Paths", *[f"- {name}: `{path}`" for name, path in saved["paths"].items()], "", "Safety: manual CSV only; no provider calls, no fair value, no trading/orders/wallet/auth."])


def collect_esports_odds_cli(provider: str = "the_odds_api", sport_keys: str = "auto", regions: str = "uk,eu,us", markets: str = "h2h,spreads,totals", odds_format: str = "decimal", bookmaker_selection_mode: str = "priority", mock: bool = False) -> str:
    load_local_env_if_present(Path.cwd())
    config = load_effective_config()
    try:
        result = collect_esports_odds(provider=provider, sport_keys=sport_keys, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, config=config, mock=mock)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = result["metrics"]
    return "\n".join(["# Collect esports odds (read-only)", *[f"{k}: {v}" for k, v in metrics.items()], "", "## Sport key statuses", _format_rows(result["statuses"], ["sport_key", "status", "rows", "events", "warnings", "rate_limit_remaining", "error"]), "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], "", "Safety: provider odds read-only; no keys printed/saved, no trading/orders/wallet/auth Polymarket, no broker."])


def esports_provider_options() -> str:
    config = load_effective_config()
    rows = provider_options_rows()
    md = provider_options_markdown(rows)
    paths = write_report_bundle(prefix="esports_provider_options", rows=rows, markdown=md, raw_payload=None, config=config, parameters={"static_only": True, "providers": [row["provider"] for row in rows], "source_endpoints": []}, metrics={"providers": len(rows)}, processed_latest_name="esports_provider_options_latest.csv")
    return "\n".join([md, "", "## Paths", *[f"- {name}: `{path}`" for name, path in paths.items()]])


def esports_provider_evaluate_cli(providers: str = "oddspapi,opticodds,pandascore,abios", games: str = "counter_strike,league_of_legends,dota2,valorant", markets: str = "series_winner,map_winner,total_maps,map_handicap", mock_if_no_key: bool = False) -> str:
    load_local_env_if_present(Path.cwd())
    config = load_effective_config()
    result = evaluate_providers(providers=split_csv(providers), games=split_csv(games), markets=split_csv(markets), mock_if_no_key=mock_if_no_key, config=config)
    m = result["metrics"]
    return "\n".join(["# Esports provider evaluation (research-only)", *[f"{k}: {v}" for k, v in m.items()], "", "## Providers", _format_rows(result["rows"], ["provider", "provider_key_present", "real_api_callable", "provider_mode_evaluated", "odds_rows", "events_rows", "recommendation_score", "decision", "warnings"]), "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], "", "Safety: read-only provider discovery/odds; no keys printed/saved; no trading/orders/wallet/auth."])


def collect_esports_odds_auto_cli(provider: str = "auto", games: str = "counter_strike,league_of_legends,dota2,valorant", markets: str = "series_winner,map_winner,total_maps,map_handicap", mock_if_no_key: bool = False) -> str:
    load_local_env_if_present(Path.cwd())
    config = load_effective_config()
    result = collect_esports_odds_auto(provider_name=provider, games=split_csv(games), markets=split_csv(markets), mock_if_no_key=mock_if_no_key, config=config)
    m = result["metrics"]
    return "\n".join(["# Collect esports odds auto (read-only)", *[f"{k}: {v}" for k, v in m.items()], "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], "", "Safety: read-only provider odds; mock rows are QA only; no trading/orders/wallet/auth."])


def esports_provider_overlap_cli(provider_odds_csv: str | Path = "data/processed/esports/esports_odds_auto_latest.csv", pm_esports_csv: str | Path = "latest", allow_mock_fair_value_for_tests: bool = False) -> str:
    config = load_effective_config()
    result = provider_overlap(provider_odds_csv=provider_odds_csv, pm_esports_csv=pm_esports_csv, config=config, allow_mock_fair_value_for_tests=allow_mock_fair_value_for_tests)
    m = result["metrics"]
    return "\n".join(["# Esports provider overlap (read-only)", *[f"{k}: {v}" for k, v in m.items()], "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], "", "Safety: overlap diagnostics only; mock cannot produce real fair value."])


def esports_provider_lifecycle(provider: str = "the_odds_api", sport_keys: str = "auto", regions: str = "uk,eu,us", markets: str = "h2h,spreads,totals", odds_format: str = "decimal", bookmaker_selection_mode: str = "priority", market_limit: int = 500, orderbook_limit: int = 200, ws_duration_seconds: float = 0, mock: bool = False, mock_if_no_key: bool = False, games: str | None = None) -> str:
    if ws_duration_seconds != 0:
        raise ValueError("esports-provider-lifecycle is research-only and currently requires --ws-duration-seconds 0")
    config = load_effective_config()
    load_local_env_if_present(Path.cwd())
    if provider == "auto" or provider in {"oddspapi", "opticodds", "pandascore", "abios"}:
        result = esports_provider_lifecycle_auto(provider_name=provider, games=split_csv(games or sport_keys if (games or sport_keys) != "auto" else "counter_strike,league_of_legends,dota2,valorant"), markets=split_csv(markets), market_limit=market_limit, orderbook_limit=orderbook_limit, mock_if_no_key=(mock_if_no_key or mock), config=config)
        m = result["metrics"]
        return "\n".join(["# Esports provider lifecycle auto (research-only)", *[f"{k}: {v}" for k, v in m.items()], "", "## Paths", *[f"- {name}: `{path}`" for name, path in result["paths"].items()], *[f"- odds.{name}: `{path}`" for name, path in result["odds"]["paths"].items()], *[f"- fair_value.{name}: `{path}`" for name, path in result["fair"]["paths"].items()], "", "Safety: read-only provider odds + PM public data; no trading/orders/wallet/auth/user WS/signing/broker/paper execution."])
    try:
        sports = discover_esports_sports(provider=provider, config=config, mock=mock)
        pm = collect_esports_markets_and_orderbooks(config=config, market_limit=market_limit, orderbook_limit=orderbook_limit)
        odds = collect_esports_odds(provider=provider, sport_keys=sport_keys, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, config=config, mock=mock)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    aliases = load_esports_aliases()
    match_result = match_esports_markets(pm["markets"], odds["rows"], aliases=aliases)
    fv_rows, match_result = build_esports_fair_value_rows(pm["markets"], pm["orderbooks"], odds["rows"], config, match_result=match_result, aliases=aliases)
    fair = save_esports_fair_value_report(fv_rows, match_result, config, parameters={"provider": provider, "sport_keys": sport_keys, "regions": regions, "markets": markets, "bookmaker_selection_mode": bookmaker_selection_mode, "ws_duration_seconds": ws_duration_seconds})
    top = sorted([r for r in fv_rows if r.get("net_edge_after_fee") not in (None, "")], key=lambda r: float(r.get("net_edge_after_fee") or 0), reverse=True)[:20]
    summary_rows = top or fv_rows[:20]
    metrics = {"sports_filtered": sports["metrics"].get("sports_filtered"), "pm_esports_markets": len(pm["markets"]), "provider_odds_rows": len(odds["rows"]), "matches": len(match_result.get("matched", [])), "fair_value_rows": len(fv_rows), "would_open_buy": sum(1 for r in fv_rows if r.get("paper_preview_action") == "WOULD_OPEN_BUY")}
    md = "\n".join(["# Esports provider lifecycle (research-only)", *[f"{k}: `{v}`" for k, v in metrics.items()], "", "## Top opportunities", markdown_table(summary_rows, ["question", "outcome", "game_title", "market_subtype", "fair_prob", "best_ask", "net_edge_after_fee", "paper_preview_action", "rejection_reason"]), "", "## Safety", "No trading, no orders, no wallet/private keys, no authenticated Polymarket endpoints, no user WS, no signing, no broker/paper execution."])
    lifecycle_paths = write_report_bundle(prefix="esports_provider_lifecycle", rows=summary_rows, markdown=md, raw_payload={"sports_paths": {k: str(v) for k, v in sports["paths"].items()}, "pm_paths": {k: str(v) for k, v in pm["paths"].items()}, "odds_paths": {k: str(v) for k, v in odds["paths"].items()}, "fair_value_paths": {k: str(v) for k, v in fair["paths"].items()}}, config=config, parameters={"provider": provider, "sport_keys": sport_keys, "regions": regions, "markets": markets, "odds_format": odds_format, "bookmaker_selection_mode": bookmaker_selection_mode, "market_limit": market_limit, "orderbook_limit": orderbook_limit, "ws_duration_seconds": ws_duration_seconds, "mock": mock, "source_endpoints": ["The Odds API sports/odds read-only", "Polymarket public Gamma/CLOB read-only"]}, metrics=metrics)
    return "\n".join([md, "", "## Paths", *[f"- lifecycle.{name}: `{path}`" for name, path in lifecycle_paths.items()], *[f"- fair_value.{name}: `{path}`" for name, path in fair["paths"].items()]])


def scan_near_certain(
    market_limit: int = 3000,
    orderbook_limit: int = 500,
    min_price: float = 0.97,
    max_price: float = 0.995,
    min_volume: float = 10000.0,
    max_days_to_expiry: float = 14.0,
    min_net_return: float = 0.005,
    disable_cache: bool = False,
    dedupe_window_hours: float = 48.0,
    full_scan: bool = False,
    max_pages: int | None = None,
    page_size: int = 100,
    rate_limit_sleep_ms: int = 0,
    mock: bool = False,
) -> str:
    """Scan near-certain/near-resolution markets. Research-only; no trades."""
    config = load_effective_config()
    result = run_near_certain_scan(
        config=config,
        market_limit=market_limit,
        orderbook_limit=orderbook_limit,
        min_price=min_price,
        max_price=max_price,
        min_volume=min_volume,
        max_days_to_expiry=max_days_to_expiry,
        min_net_return=min_net_return,
        disable_cache=disable_cache,
        dedupe_window_hours=dedupe_window_hours,
        full_scan=full_scan,
        max_pages=max_pages,
        page_size=page_size,
        rate_limit_sleep_ms=rate_limit_sleep_ms,
        mock=mock,
    )
    m = result["metrics"]
    top = sorted(result["rows"], key=lambda row: (float(row.get("confidence_score") or 0), float(row.get("net_return_if_correct") or 0)), reverse=True)[:10]
    return "\n".join([
        "# Near-certain scan (research-only)",
        *[f"{key}: {value}" for key, value in m.items()],
        "",
        "## Top 10 candidates",
        _format_rows(top, ["question", "outcome", "best_ask", "net_return_if_correct", "net_return_per_day", "hours_to_expiry", "confidence_score", "resolution_risk_score", "recommendation"]),
        "",
        "## Rejection reasons",
        *[f"- {key}: {value}" for key, value in result["meta"].get("rejection_reasons", {}).items()],
        "",
        "## Paths",
        *[f"- {name}: `{path}`" for name, path in result["paths"].items()],
        "",
        "Safety: HIGH_CONFIDENCE_RESEARCH is not a trade signal; public/read-only Gamma+CLOB only; no auth, wallet, orders, broker, paper execution, Telegram, or alerts.",
    ])


def near_certain_loop(
    iterations: int = 6,
    interval_seconds: float = 1800.0,
    market_limit: int = 3000,
    orderbook_limit: int = 500,
    min_price: float = 0.97,
    max_price: float = 0.995,
    min_volume: float = 10000.0,
    max_days_to_expiry: float = 14.0,
    min_net_return: float = 0.005,
    disable_cache: bool = False,
    dedupe_window_hours: float = 48.0,
    full_scan: bool = False,
    max_pages: int | None = None,
    page_size: int = 100,
    rate_limit_sleep_ms: int = 0,
    mock: bool = False,
) -> str:
    config = load_effective_config()
    result = run_near_certain_loop(config=config, iterations=iterations, interval_seconds=interval_seconds, market_limit=market_limit, orderbook_limit=orderbook_limit, min_price=min_price, max_price=max_price, min_volume=min_volume, max_days_to_expiry=max_days_to_expiry, min_net_return=min_net_return, disable_cache=disable_cache, dedupe_window_hours=dedupe_window_hours, full_scan=full_scan, max_pages=max_pages, page_size=page_size, rate_limit_sleep_ms=rate_limit_sleep_ms, mock=mock)
    return "\n".join([
        "# Near-certain loop (research-only)",
        *[f"{key}: {value}" for key, value in result["metrics"].items()],
        "",
        "## Iterations",
        _format_rows(result["iterations"], ["iteration", "markets_downloaded", "orderbook_tokens_checked", "candidates", "high_confidence_research", "rejected", "errors", "latest_csv"]),
        "",
        "Safety: repeated research scans only; no alerts/trades/orders/wallet/auth/broker/paper execution.",
    ])


def near_certain_watch(
    iterations: int = 12,
    interval_seconds: float = 300.0,
    market_limit: int = 3000,
    orderbook_limit: int = 500,
    min_price: float = 0.97,
    max_price: float = 0.995,
    min_volume: float = 10000.0,
    max_days_to_expiry: float = 14.0,
    min_net_return: float = 0.005,
    run_forever: bool = False,
    duration_minutes: float | None = None,
    duration_seconds: float | None = None,
    iterations_explicit_priority: bool = False,
    session_name: str = "local-watch",
    refresh_terminal: bool = False,
    clear_screen: bool = False,
    print_top_n: int = 10,
    only_new: bool = False,
    disable_cache: bool = False,
    cache_window_hours: float = 48.0,
    save_rejected: bool = False,
    show_rejections: bool = True,
    show_deltas: bool = True,
    show_health: bool = True,
    show_final_table: bool = True,
    export_session_summary: bool = True,
    status_every_seconds: float = 0.0,
    compact: bool = False,
    verbose: bool = False,
    sleep_jitter_seconds: float = 0.0,
    continue_on_error: bool = True,
    full_scan: bool = False,
    max_pages: int | None = None,
    page_size: int = 100,
    rate_limit_sleep_ms: int = 0,
    rejected_examples_per_reason: int = 10,
    show_alpha_families: bool = False,
    show_sensitivity_summary: bool = False,
    mock: bool = False,
) -> str:
    """Watch near-certain scanner locally. Research-only; no external alerts/trades."""
    config = load_effective_config()
    args = argparse.Namespace(
        iterations=iterations,
        interval_seconds=interval_seconds,
        market_limit=market_limit,
        orderbook_limit=orderbook_limit,
        min_price=min_price,
        max_price=max_price,
        min_volume=min_volume,
        max_days_to_expiry=max_days_to_expiry,
        min_net_return=min_net_return,
        run_forever=run_forever,
        duration_minutes=duration_minutes,
        duration_seconds=duration_seconds,
        iterations_explicit_priority=iterations_explicit_priority,
        session_name=session_name,
        refresh_terminal=refresh_terminal or clear_screen,
        clear_screen=clear_screen,
        print_top_n=print_top_n,
        only_new=only_new,
        disable_cache=disable_cache,
        cache_window_hours=cache_window_hours,
        save_rejected=save_rejected,
        show_rejections=show_rejections,
        show_deltas=show_deltas,
        show_health=show_health,
        show_final_table=show_final_table,
        export_session_summary=export_session_summary,
        status_every_seconds=status_every_seconds,
        compact=compact,
        verbose=verbose,
        sleep_jitter_seconds=sleep_jitter_seconds,
        continue_on_error=continue_on_error,
        full_scan=full_scan,
        max_pages=max_pages,
        page_size=page_size,
        rate_limit_sleep_ms=rate_limit_sleep_ms,
        rejected_examples_per_reason=rejected_examples_per_reason,
        show_alpha_families=show_alpha_families,
        show_sensitivity_summary=show_sensitivity_summary,
        mock=mock,
    )
    result = run_near_certain_watch(config, args, print_final=False)
    lines = [
        "# Near-certain watch completed (research-only)",
        *[f"{k}: {v}" for k, v in result.summary.items() if k not in {"best_candidate_overall", "artifacts", "final_candidates", "filter_sensitivity_top", "ladder_anomalies_top", "domain_breakdown", "alpha_family_summary"}],
    ]
    if show_alpha_families:
        lines.extend([
            "",
            "## Alpha families",
            _format_rows(result.summary.get("alpha_family_summary", []), ["alpha_family", "total_count", "official_candidates", "watch_only", "review_manually", "recommended_action"]),
        ])
    if show_sensitivity_summary:
        lines.extend([
            "",
            "## Filter sensitivity (hypothetical; official decision unchanged)",
            _format_rows(result.summary.get("filter_sensitivity_top", []), ["scenario_id", "min_price", "max_price", "min_net_return", "min_depth_top", "max_days_to_expiry", "hypothetical_candidate_count", "delta_vs_official_candidates"]),
        ])
    lines.extend([
        "",
        "## Paths",
        *[f"- {name}: `{path}`" for name, path in result.paths.items()],
        "",
        "Safety: public/read-only Gamma+CLOB only; no auth, wallet, orders, signing, broker, paper execution, Telegram, or alerts.",
    ])
    return "\n".join(lines)

def provider_real_lifecycle_multi(
    provider: str = "the_odds_api",
    mock_provider: bool = False,
    sport_keys: str | None = None,
    regions: str | None = None,
    markets: str | None = None,
    odds_format: str | None = None,
    bookmaker_selection_mode: str | None = None,
    market_limit: int = 1000,
    orderbook_limit: int = 500,
    ws_duration_seconds: float = 0,
    ws_max_messages: int | None = None,
    max_tokens: int = 20,
    enable_reconciliation: bool = True,
    reconciliation_interval_seconds: float | None = None,
    review_csv: str | Path | None = None,
    include_research_candidates: bool = False,
    track_high_confidence: bool = True,
    fallback_executable: bool = False,
    min_edge_net: float | None = None,
    max_spread: float | None = None,
    dry_run: bool = True,
) -> str:
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    args = {"provider": provider, "mock_provider": mock_provider, "sport_keys": sport_keys or ",".join(config.odds_provider_football_sport_keys), "regions": regions or config.odds_provider_multi_league_regions, "markets": markets or config.odds_provider_multi_league_markets, "odds_format": odds_format or config.odds_provider_multi_league_odds_format, "bookmaker_selection_mode": bookmaker_selection_mode or config.odds_provider_multi_league_bookmaker_selection_mode, "market_limit": market_limit, "orderbook_limit": orderbook_limit, "ws_duration_seconds": ws_duration_seconds, "ws_max_messages": ws_max_messages, "max_tokens": max_tokens, "enable_reconciliation": enable_reconciliation, "reconciliation_interval_seconds": reconciliation_interval_seconds, "review_csv": str(review_csv) if review_csv else None, "include_research_candidates": include_research_candidates, "track_high_confidence": track_high_confidence, "fallback_executable": fallback_executable, "min_edge_net": min_edge_net, "max_spread": max_spread, "dry_run": dry_run}
    try:
        result = run_provider_real_lifecycle_multi(config, args)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = result["metrics"]
    return "\n".join([
        "# Provider real lifecycle multi-league (read-only)",
        *[f"{k}: {v}" for k, v in metrics.items()],
        "",
        "## Top opportunities",
        _format_rows(result.get("preview_rows", [])[:20], ["question", "outcome", "selection_source", "lifecycle_mode", "bookmaker", "fair_prob", "best_ask", "gross_edge", "estimated_fee_per_share", "net_edge_after_fee", "paper_preview_action", "paper_preview_reason"]),
        "",
        "## Paths",
        *[f"- {name}: `{path}`" for name, path in result["paths"].items()],
        "",
        "Safety: read-only provider odds + public PM data only; no trading/orders/wallet/auth/user WS/signing/broker/paper execution.",
    ])

def multi_league_research_loop(
    provider: str = "the_odds_api",
    mock_provider: bool = False,
    sport_keys: str | None = None,
    regions: str | None = None,
    markets: str | None = None,
    odds_format: str | None = None,
    bookmaker_selection_mode: str | None = None,
    market_limit: int = 1000,
    orderbook_limit: int = 500,
    iterations: int = 1,
    interval_seconds: float = 300,
    ws_duration_seconds: float = 0,
    ws_max_messages: int | None = None,
    max_tokens: int = 25,
    enable_reconciliation: bool = True,
    reconciliation_interval_seconds: float | None = None,
    skip_sleep_for_test: bool = False,
    continue_on_error: bool = True,
    review_csv: str | Path | None = None,
    include_research_candidates: bool = False,
    track_high_confidence: bool = True,
    fallback_executable: bool = True,
) -> str:
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    args = {
        "provider": provider,
        "mock_provider": mock_provider,
        "sport_keys": sport_keys or ",".join(config.odds_provider_football_sport_keys),
        "regions": regions or config.odds_provider_multi_league_regions,
        "markets": markets or config.odds_provider_multi_league_markets,
        "odds_format": odds_format or config.odds_provider_multi_league_odds_format,
        "bookmaker_selection_mode": bookmaker_selection_mode or config.odds_provider_multi_league_bookmaker_selection_mode,
        "market_limit": market_limit,
        "orderbook_limit": orderbook_limit,
        "iterations": iterations,
        "interval_seconds": interval_seconds,
        "ws_duration_seconds": ws_duration_seconds,
        "ws_max_messages": ws_max_messages,
        "max_tokens": max_tokens,
        "enable_reconciliation": enable_reconciliation,
        "reconciliation_interval_seconds": reconciliation_interval_seconds,
        "skip_sleep_for_test": skip_sleep_for_test,
        "continue_on_error": continue_on_error,
        "review_csv": str(review_csv) if review_csv else None,
        "include_research_candidates": include_research_candidates,
        "track_high_confidence": track_high_confidence,
        "fallback_executable": fallback_executable,
    }
    try:
        result = run_multi_league_repeated_research(config, args)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = result.metrics
    return "\n".join(
        [
            "# Multi-league research loop (read-only)",
            *[f"{key}: {value}" for key, value in metrics.items()],
            "",
            "## Iterations",
            _format_rows(result.iteration_rows, ["iteration", "provider_rows", "provider_events", "valid_groups", "high_confidence_matches", "research_candidates", "would_open_buy_count", "positive_net_edge_below_threshold_count", "best_question", "best_net_edge_after_fee", "error_status", "error_message"]),
            "",
            "## Threshold sensitivity",
            _format_rows(result.threshold_rows, ["threshold", "would_open_buy_count_at_threshold", "avg_net_edge_at_threshold", "max_net_edge_at_threshold", "candidates_by_market_type", "candidates_by_sport_key", "candidates_by_bookmaker"]),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in result.paths.items()],
            "",
            "Safety: read-only provider odds + public PM data only; no trading/orders/wallet/auth/user WS/signing/broker/paper execution.",
        ]
    )

def football_odds_coverage(odds_csv: str | Path = "data/processed/external_odds/the_odds_api_football_odds_latest.csv") -> str:
    """Generate provider coverage report from stored football odds. No trades."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    result = generate_football_odds_coverage(odds_csv, config, config.resolved_data_dir())
    metrics = result["metrics"]
    paths = result["paths"]
    return "\n".join(
        [
            "# Football odds provider coverage",
            *[f"{key}: {value}" for key, value in metrics.items()],
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: coverage/reporting only; no trading, no orders, no wallet, no authenticated Polymarket endpoints.",
        ]
    )


def diagnose_football_provider_matching(
    *,
    manual_odds_csv: str | Path | None = None,
    provider_odds_csv: str | Path = "data/processed/external_odds/the_odds_api_football_odds_latest.csv",
    pm_markets: str | Path | None = "latest",
    pm_orderbooks: str | Path | None = "latest",
    fair_value_csv: str | Path | None = None,
    output_dir: str | Path = "data/reports/football_only",
    max_time_diff_minutes: int = 180,
    alias_suggestions: bool = True,
    include_row_level: bool = True,
) -> str:
    """Diagnose provider matching coverage vs manual odds and PM universe. No trades."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    result = build_diagnostics_report(
        manual_odds_csv=manual_odds_csv,
        provider_odds_csv=provider_odds_csv,
        pm_markets=pm_markets,
        pm_orderbooks=pm_orderbooks,
        fair_value_csv=fair_value_csv,
        output_dir=output_dir,
        max_time_diff_minutes=max_time_diff_minutes,
        alias_suggestions=alias_suggestions,
        include_row_level=include_row_level,
        config=config,
        data_dir=config.resolved_data_dir(),
    )
    metrics = result["metrics"]
    paths = result["paths"]
    return "\n".join(
        [
            "# Football provider matching diagnostics (read-only)",
            *[f"{key}: {value}" for key, value in metrics.items() if key != "bookmaker_coverage_summary"],
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: diagnostics/reporting only; no trading, no orders, no wallet, no authenticated Polymarket endpoints, no broker.",
        ]
    )


def football_provider_dry_run(
    *,
    provider: str = "the_odds_api",
    sport_key: str = "soccer_epl",
    regions: str = "uk,eu",
    markets: str = "h2h,totals",
    odds_format: str = "decimal",
    bookmakers: str | None = None,
    bookmaker_priority: str | None = None,
    max_bookmakers_per_event: int | None = None,
    bookmaker_selection_mode: str | None = None,
    mock: bool = False,
    review_csv: str | Path = "data/manual_odds/football_candidate_review_approved_v1.csv",
) -> str:
    """Run read-only provider collection -> validation/fair-value metadata -> coverage."""
    env_file_loaded = load_local_env_if_present(Path.cwd())
    key_loaded = is_secret_loaded("THE_ODDS_API_KEY")
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    try:
        collection = collect_football_odds_provider(
            provider=provider,
            sport_key=sport_key,
            regions=regions,
            markets=markets,
            odds_format=odds_format,
            bookmakers=bookmakers,
            mock=mock,
            config=config,
            bookmaker_priority=_split_cli_csv(bookmaker_priority) if bookmaker_priority else None,
            max_bookmakers_per_event=max_bookmakers_per_event,
            bookmaker_selection_mode=bookmaker_selection_mode,
        )
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    latest_csv = collection["paths"]["latest_csv"]
    effective_review_csv = Path(review_csv) if review_csv and Path(review_csv).exists() else None
    fair_value_output = football_fair_value(latest_csv, review_csv=effective_review_csv)
    coverage = generate_football_odds_coverage(latest_csv, config, config.resolved_data_dir(), command="football-provider-dry-run")
    provider_metadata = collection.get("provider_metadata") or {}
    validation_summary = ((collection.get("validation") or {}).get("summary") or {})
    fair_metrics = _parse_key_value_summary(fair_value_output)
    response_headers_safe = provider_metadata.get("response_headers_safe") or {}
    rate_limit_remaining = response_headers_safe.get("x-requests-remaining") or response_headers_safe.get("x-ratelimit-remaining") or response_headers_safe.get("ratelimit-remaining")
    fair_value_report_path = _extract_path_from_output(fair_value_output, "fair_value.report_markdown")
    return "\n".join(
        [
            "# Football provider dry-run (read-only)",
            f"provider: {provider}",
            f"mock: {mock}",
            f"local_env_loaded: {env_file_loaded}",
            f"THE_ODDS_API_KEY loaded: {key_loaded}",
            f"provider_rows: {len(collection['rows'])}",
            f"raw_provider_rows: {len(collection.get('raw_rows_normalized') or collection['rows'])}",
            f"rows_after_selection: {len(collection['rows'])}",
            f"valid_groups: {validation_summary.get('valid_groups')}",
            f"provider_events: {coverage['metrics'].get('provider_events')}",
            f"bookmakers: {coverage['metrics'].get('provider_bookmakers')}",
            f"matched_high_confidence: {fair_metrics.get('high_confidence_matches')}",
            f"research_candidates: {fair_metrics.get('research_candidates')}",
            f"eligible_for_paper: {fair_metrics.get('eligible_for_paper')}",
            f"coverage_report_path: `{coverage['paths']['markdown']}`",
            f"fair_value_report_path: `{fair_value_report_path}`",
            f"rate_limit_remaining: {rate_limit_remaining}",
            f"selected_bookmakers: {provider_metadata.get('selected_bookmakers')}",
            "",
            "## Provider paths",
            *[f"- provider.{name}: `{path}`" for name, path in collection["paths"].items()],
            "",
            "## Coverage paths",
            *[f"- coverage.{name}: `{path}`" for name, path in coverage["paths"].items()],
            "",
            "Safety: provider odds/fair-value metadata/coverage only; no PaperBroker, no BacktestEngine, no PaperTrade, no live paper, no orders.",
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
    filter_result = filter_pm_markets_for_provider_matching(markets, snapshots, config)
    filtered_markets = filter_result["supported_markets"]
    match_result = match_polymarket_to_external(filtered_markets, external_rows, aliases=aliases)
    match_result["pm_universe_filter_summary"] = filter_result["summary"]
    rows, match_result = build_external_fair_value_rows(filtered_markets, snapshots, external_rows, config, match_result=match_result, aliases=aliases)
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


def football_fair_value(odds_csv: str | Path = "data/examples/external_odds_football_example.csv", *, review_csv: str | Path | None = None) -> str:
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
    filter_result = filter_pm_markets_for_provider_matching(markets, snapshots, config)
    filtered_markets = filter_result["supported_markets"]
    match_result = match_polymarket_to_external(filtered_markets, external_rows, aliases=aliases)
    match_result["pm_universe_filter_summary"] = filter_result["summary"]
    match_paths = save_matching_report(
        match_result,
        config,
        data_dir,
        universe_profile="football_only",
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
        external_rows_count=len(external_rows),
        polymarket_markets_count=len(filtered_markets),
    )
    review_paths = save_positive_matches_review(
        match_result,
        config,
        data_dir,
        universe_profile="football_only",
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "universe_profile": "football_only"},
    )
    review_rows = load_review_csv(review_csv)
    rows, match_result = build_external_fair_value_rows(filtered_markets, snapshots, external_rows, config, match_result=match_result, aliases=aliases, review_rows=review_rows)
    fair_paths = save_external_fair_value_report(
        rows,
        match_result,
        config,
        data_dir,
        universe_profile="football_only",
        command="football-fair-value",
        parameters={"odds_csv": str(odds_csv), "review_csv": str(review_csv) if review_csv else None, "universe_profile": "football_only"},
    )
    metrics = fair_value_metrics(rows, match_result)
    top_candidates = sorted([row for row in rows if row.get("candidate")], key=lambda row: float(row.get("edge_net") or 0.0), reverse=True)[:10]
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
            f"research_candidates: {metrics['research_candidates']}",
            f"approved_candidates: {metrics['approved_candidates']}",
            f"approved_matches: {metrics['approved_matches']}",
            f"approved_open_buy_candidates: {metrics['approved_open_buy_candidates']}",
            f"eligible_for_paper: {metrics['eligible_for_paper']}",
            f"eligible_for_paper_rows: {metrics['eligible_for_paper_rows']}",
            f"missing_manual_review: {metrics['missing_manual_review']}",
            f"rejected_by_manual_review: {metrics['rejected_by_manual_review']}",
            f"sell_candidates_blocked_no_position: {metrics['sell_candidates_blocked_no_position']}",
            f"line_mismatch_rejections: {metrics['line_mismatch_rejections']}",
            f"unsupported_market_type_rejections: {metrics['unsupported_market_type_rejections']}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}; no matches/candidates generated."] if not markets else []),
            "",
            "## Top candidates",
            _format_top_candidates(top_candidates),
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


def prepare_football_paper_review(
    fair_value_csv: str | Path = "data/processed/external_fair_value/external_fair_value_football_latest.csv",
    *,
    output: str | Path = "data/manual_odds/football_candidate_review_approved_v1.csv",
) -> str:
    """Prepare candidate-level review CSV. No trades, no broker, no paper execution."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only")
    result = prepare_candidate_review_csv(fair_value_csv, output, config)
    metrics = result["metrics"]
    missing_explicit = result["missing_explicit_open_buys"]
    return "\n".join(
        [
            "# Prepare football paper review (metadata-only)",
            *[f"{key}: {value}" for key, value in metrics.items()],
            f"csv: `{result['csv']}`",
            f"meta: `{result['meta']}`",
            *([f"warning_missing_explicit_open_buy: market_id={item['market_id']} token_id={item['token_id']}" for item in missing_explicit] if missing_explicit else []),
            "Safety: review CSV only; no paper trades, no live trades, no orders, no wallet, no keys, no broker.",
        ]
    )


def football_candidate_log(
    ready_csv: str | Path = "data/reports/football_only/football_ready_for_paper_latest.csv",
    *,
    odds_csv: str | Path | None = None,
    review_csv: str | Path | None = None,
    iterations: int = 1,
    interval_seconds: float = 0.0,
) -> str:
    """Log ready-for-paper candidates over read-only CLOB books. No trades."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only")
    result = run_football_candidate_log(
        ready_csv=ready_csv,
        odds_csv=odds_csv,
        review_csv=review_csv,
        iterations=iterations,
        interval_seconds=interval_seconds,
        config=config,
    )
    metrics = result["metrics"]
    paths = result["paths"]
    return "\n".join(
        [
            "# Football candidate log (research-only)",
            f"ready_csv: `{result['ready_csv']}`",
            *[f"{key}: {value}" for key, value in metrics.items()],
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: logging/research only; public read-only CLOB /book; no paper trades, no live trades, no orders, no wallet, no keys, no broker.",
        ]
    )


def audit_football_candidates_cli(fair_value_csv: str | Path = "data/processed/external_fair_value/external_fair_value_football_latest.csv") -> str:
    """Audit generated football fair-value candidates. No trades."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only")
    data_dir = config.resolved_data_dir()
    result = audit_football_candidates(fair_value_csv, config, data_dir, universe_profile="football_only")
    metrics = result["metrics"]
    return "\n".join(
        [
            "# Football candidate audit (research-only)",
            *[f"{key}: {value}" for key, value in metrics.items()],
            "",
            "## Audit paths",
            f"- csv: `{result['csv']}`",
            f"- markdown: `{result['markdown']}`",
            f"- meta_json: `{result['meta_json']}`",
            "Safety: audit/reporting only; no paper trades, no live trades, no orders, no wallet, no keys.",
        ]
    )


def smart_wallet_market(
    *,
    condition_id: str,
    top_wallets: int = 50,
    sort_by: str = "TOTAL_PNL",
    include_trades: bool = True,
    taker_only: bool = True,
    output_dir: str | Path = Path("data/reports/smart_wallets"),
    max_position_pages: int = 3,
    position_page_size: int = 500,
    trade_page_size: int = 1000,
    max_trades_per_wallet: int = 1000,
    max_trade_pages_per_wallet: int = 1,
    sleep_seconds: float = 0.0,
    allow_large_scan: bool = False,
    use_cache: bool = False,
    cache_dir: str | Path = Path("data/cache/smart_wallets"),
    with_markouts: bool = False,
    horizons: str = "60,300,900,3600",
    price_source: str | Path = "auto",
    max_snapshot_lag_seconds: int = 120,
    wallet_source: str = "auto",
    max_market_trade_pages: int = 3,
    max_market_trades: int = 3000,
) -> str:
    """Collect public Data API smart-wallet research artifacts for one market."""
    short_condition = _safe_condition_short(condition_id)
    timestamp = _utc_timestamp_for_path()
    run_dir = Path(output_dir) / f"{short_condition}_{timestamp}"
    markout_result: dict[str, Any] | None = None
    try:
        dataset = collect_market_smart_wallets(
            condition_id=condition_id,
            top_wallets=top_wallets,
            sort_by=sort_by,
            include_trades=include_trades,
            taker_only=taker_only,
            max_position_pages=max_position_pages,
            position_page_size=position_page_size,
            trade_page_size=trade_page_size,
            max_trades_per_wallet=max_trades_per_wallet,
            max_trade_pages_per_wallet=max_trade_pages_per_wallet,
            sleep_seconds=sleep_seconds,
            allow_large_scan=allow_large_scan,
            use_cache=use_cache,
            cache_dir=cache_dir,
            wallet_source=wallet_source,
            max_market_trade_pages=max_market_trade_pages,
            max_market_trades=max_market_trades,
        )
        positions = list(getattr(dataset, "positions", []) or dataset["positions"])
        trades = list(getattr(dataset, "trades", []) or dataset["trades"])
        profiles = build_wallet_profiles(positions, trades)
        metadata = dict(getattr(dataset, "meta", {}) or {})
        report_path = write_smart_wallet_report(condition_id, positions, trades, profiles, run_dir, metadata=metadata)
    except SmartWalletDataError as exc:
        raise SystemExit(f"Smart wallet data collection failed: {exc}") from exc
    if with_markouts:
        markout_result = run_smart_wallet_markout_analysis(
            input_dir=run_dir,
            condition_id=condition_id,
            price_source=price_source,
            horizons_seconds=_parse_horizons(horizons),
            max_snapshot_lag_seconds=max_snapshot_lag_seconds,
            output_dir=run_dir,
        )
    paths = {
        "output_dir": run_dir,
        "positions_csv": run_dir / "smart_wallet_positions.csv",
        "trades_csv": run_dir / "smart_wallet_trades.csv",
        "profiles_csv": run_dir / "smart_wallet_profiles.csv",
        "metadata_json": run_dir / "smart_wallet_collection_metadata.json",
        "report_md": report_path,
    }
    if markout_result:
        paths.update(markout_result.get("paths", {}))
    meta = dict(getattr(dataset, "meta", {}) or {})
    partial_market_warning: list[str] = []
    if bool(meta.get("partial_market_trade_collection")):
        http_sample = meta.get("market_trade_http_error_sample") if isinstance(meta.get("market_trade_http_error_sample"), dict) else {}
        status_code = http_sample.get("status_code") or meta.get("market_trade_failed_status_code") or "unknown"
        partial_market_warning = [
            f"Warning: market trade collection stopped early after {meta.get('market_trade_pages_fetched', 0)} successful pages due to HTTP {status_code}. Results are partial.",
            "",
        ]
    return "\n".join(
        [
            "# Smart wallet market research (read-only)",
            *partial_market_warning,
            f"condition_id: {condition_id}",
            f"top_wallets_requested: {meta.get('top_wallets_requested', top_wallets)}",
            f"top_wallets_effective: {meta.get('top_wallets_effective', top_wallets)}",
            f"sort_by: {sort_by}",
            f"include_trades: {include_trades}",
            f"taker_only: {taker_only}",
            f"wallet_source_requested: {meta.get('wallet_source_requested', wallet_source)}",
            f"wallet_source_effective: {meta.get('wallet_source_effective', wallet_source)}",
            f"allow_large_scan: {allow_large_scan}",
            f"pages_fetched: {meta.get('pages_fetched', 0)}",
            f"capped_by_safety: {meta.get('capped_by_safety', False)}",
            f"positions: {len(positions)}",
            f"trades: {len(trades)}",
            f"profiles: {len(profiles)}",
            f"with_markouts: {with_markouts}",
            *([f"markouts: {markout_result.get('markouts_count', 0)}", f"ok_markouts: {markout_result.get('ok_markouts_count', 0)}"] if markout_result else []),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: public read-only GET endpoints only; no auth, no wallets/private keys/signing, no order posting/cancelation, no broker, no execution, no paper integration.",
        ]
    )


def smart_wallet_markouts(
    *,
    input_dir: str | Path,
    condition_id: str,
    price_source: str | Path = "auto",
    horizons: str = "60,300,900,3600",
    max_snapshot_lag_seconds: int = 120,
    output_dir: str | Path | None = None,
) -> str:
    """Run local smart-wallet markout analysis from existing collected artifacts."""
    result = run_smart_wallet_markout_analysis(
        input_dir=input_dir,
        condition_id=condition_id,
        price_source=price_source,
        horizons_seconds=_parse_horizons(horizons),
        max_snapshot_lag_seconds=max_snapshot_lag_seconds,
        output_dir=output_dir,
    )
    price_meta = result.get("price_metadata", {}) or {}
    no_snapshots = not price_meta.get("compatible_snapshots", 0)
    paths = result.get("paths", {}) or {}
    return "\n".join(
        [
            "# Smart wallet markouts (local/offline)",
            f"condition_id: {condition_id}",
            f"input_dir: {input_dir}",
            f"output_dir: {result.get('output_dir')}",
            f"price_source: {price_source}",
            f"horizons: {','.join(str(item) for item in _parse_horizons(horizons))}",
            f"max_snapshot_lag_seconds: {max_snapshot_lag_seconds}",
            f"trades: {result.get('trades_count', 0)}",
            f"compatible_price_snapshots: {price_meta.get('compatible_snapshots', 0)}",
            f"markouts: {result.get('markouts_count', 0)}",
            f"ok_markouts: {result.get('ok_markouts_count', 0)}",
            f"summaries: {result.get('summaries_count', 0)}",
            *(["No compatible local price snapshots found."] if no_snapshots else []),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: local/offline research-only; no network markouts, no auth, no wallets/private keys/signing, no order posting/cancelation, no broker, no execution, no paper integration.",
        ]
    )


def smart_wallet_systematics(
    *,
    input_dir: str | Path,
    output_dir: str | Path | None = None,
    min_trades: int = 5,
) -> str:
    """Run local systematic wallet behavior analysis from existing artifacts."""
    input_path = Path(input_dir)
    output_path = Path(output_dir) if output_dir is not None else input_path
    trades_df = _read_optional_csv(input_path / "smart_wallet_trades.csv")
    profiles_df = _read_optional_csv(input_path / "smart_wallet_profiles.csv")
    positions_df = _read_optional_csv(input_path / "smart_wallet_positions.csv")

    features = build_systematic_wallet_features(trades_df, profiles_df=profiles_df, positions_df=positions_df)
    paths = write_systematic_wallet_report(
        features,
        output_path,
        title=f"Systematic Wallet Behavior Analysis: {input_path.name}",
        context=f"input_dir={input_path}",
    )

    printable = features.copy()
    if not printable.empty and "n_trades" in printable.columns:
        printable = printable[printable["n_trades"].fillna(0).astype(float) >= max(int(min_trades), 0)]
    if printable.empty:
        printable = features.copy()
    if not printable.empty and "systematic_behavior_score" in printable.columns:
        printable = printable.sort_values(["systematic_behavior_score", "n_trades", "gross_volume"], ascending=[False, False, False]).head(10)

    top_lines = _systematic_top_lines(printable)
    candidate_count = _systematic_candidate_count(features)
    low_sample_count = int(features.get("low_sample", []).sum()) if not features.empty and "low_sample" in features.columns else 0
    no_trades_count = int(features.get("no_trades_found", []).sum()) if not features.empty and "no_trades_found" in features.columns else 0
    active_count = int((features.get("n_trades", []).fillna(0).astype(float) >= max(int(min_trades), 0)).sum()) if not features.empty and "n_trades" in features.columns else 0
    return "\n".join(
        [
            "# Smart wallet systematic behavior analysis (local/offline)",
            f"input_dir: {input_path}",
            f"output_dir: {output_path}",
            f"min_trades_for_printed_top: {min_trades}",
            f"trades_rows: {len(trades_df)}",
            f"profiles_rows: {len(profiles_df)}",
            f"positions_rows: {len(positions_df)}",
            f"feature_wallets: {len(features)}",
            f"active_wallets_min_trades: {active_count}",
            f"candidate_systematic_wallets: {candidate_count}",
            f"low_sample_wallets: {low_sample_count}",
            f"no_trades_found_wallets: {no_trades_count}",
            "",
            "## Top 10 by systematic_behavior_score",
            *(top_lines or ["_No feature rows available._"]),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: local/offline research-only; no network, no auth, no wallets/private keys/signing, no order posting/cancelation, no broker, no execution, no copy-trading, no paper/live trading. Labels describe systematic wallet behavior candidates only; they are not identity claims or tradable alpha.",
        ]
    )


def _read_optional_csv(path: Path):
    import pandas as pd

    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    except Exception as exc:  # pragma: no cover - defensive CLI path
        return pd.DataFrame([{"_load_error": f"{type(exc).__name__}: {exc}", "_path": str(path)}])


def _systematic_candidate_count(features):
    if features is None or features.empty or "classification" not in features.columns:
        return 0
    labels = {"SYSTEMATIC_TAKER_CANDIDATE", "MARKET_MAKER_LIKE"}
    return int(features["classification"].astype(str).isin(labels).sum())


def _systematic_top_lines(features) -> list[str]:
    if features is None or features.empty:
        return []
    columns = [
        "proxy_wallet",
        "classification",
        "systematic_behavior_score",
        "n_trades",
        "gross_volume",
        "repeated_size_ratio",
        "interarrival_cv",
        "n_markets",
    ]
    available = [column for column in columns if column in features.columns]
    lines: list[str] = []
    for _, row in features[available].head(10).iterrows():
        wallet = str(row.get("proxy_wallet", ""))
        short_wallet = f"{wallet[:8]}…{wallet[-4:]}" if len(wallet) > 14 else wallet
        lines.append(
            "- "
            + ", ".join(
                [
                    f"wallet={short_wallet}",
                    f"classification={row.get('classification', '')}",
                    f"score={_fmt_cli_number(row.get('systematic_behavior_score'))}",
                    f"n_trades={_fmt_cli_number(row.get('n_trades'), digits=0)}",
                    f"gross_volume={_fmt_cli_number(row.get('gross_volume'))}",
                    f"repeated_size_ratio={_fmt_cli_number(row.get('repeated_size_ratio'))}",
                    f"interarrival_cv={_fmt_cli_number(row.get('interarrival_cv'))}",
                    f"n_markets={_fmt_cli_number(row.get('n_markets'), digits=0)}",
                ]
            )
        )
    return lines


def _fmt_cli_number(value: Any, *, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number != number:
        return ""
    if digits == 0:
        return str(int(round(number)))
    return f"{number:.{digits}f}"


def smart_wallet_snapshot_diagnose(
    *,
    input_dir: str | Path,
    condition_id: str | None = None,
    price_source: str | Path = "auto",
    output_dir: str | Path | None = None,
) -> str:
    """Diagnose local snapshot coverage for existing smart-wallet trades."""
    input_path = Path(input_dir)
    output_path = Path(output_dir) if output_dir is not None else input_path
    trades = load_wallet_trades_csv(input_path / "smart_wallet_trades.csv")
    snapshots, price_meta = load_price_snapshots(
        price_source,
        condition_id=condition_id,
        search_roots=[input_path, Path("data")],
    )
    result = write_snapshot_coverage_diagnostics(
        trades,
        snapshots,
        output_path,
        condition_id=condition_id,
        price_metadata=price_meta,
    )
    diagnostics = result["diagnostics"]
    paths = result["paths"]
    return "\n".join(
        [
            "# Smart wallet snapshot coverage diagnostics (local/offline)",
            f"condition_id: {condition_id or ''}",
            f"input_dir: {input_path}",
            f"output_dir: {output_path}",
            f"price_source: {price_source}",
            f"n_trades: {diagnostics.get('n_trades', 0)}",
            f"n_unique_trade_assets: {diagnostics.get('n_unique_trade_assets', 0)}",
            f"n_snapshots: {diagnostics.get('n_snapshots', 0)}",
            f"n_unique_snapshot_assets: {diagnostics.get('n_unique_snapshot_assets', 0)}",
            f"asset_intersection_count: {diagnostics.get('asset_intersection_count', 0)}",
            f"required_assets_count: {diagnostics.get('required_assets_count', 0)}",
            f"assets_with_snapshot_coverage: {len(diagnostics.get('assets_with_snapshot_coverage', []) or [])}",
            f"assets_missing_snapshot_coverage: {len(diagnostics.get('assets_missing_snapshot_coverage', []) or [])}",
            f"assets_with_time_overlap: {len(diagnostics.get('assets_with_time_overlap', []) or [])}",
            f"assets_missing_time_overlap: {len(diagnostics.get('assets_missing_time_overlap', []) or [])}",
            f"recommended_next_action: {diagnostics.get('recommended_next_action', '')}",
            f"trade_time_min: {diagnostics.get('trade_time_min', '')}",
            f"trade_time_max: {diagnostics.get('trade_time_max', '')}",
            f"snapshot_time_min: {diagnostics.get('snapshot_time_min', '')}",
            f"snapshot_time_max: {diagnostics.get('snapshot_time_max', '')}",
            f"likely_failure_reason: {diagnostics.get('likely_failure_reason', '')}",
            *(["No compatible local price snapshots found."] if not diagnostics.get("n_snapshots", 0) else []),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: local/offline diagnostics only; no network markouts, no auth, no wallets/private keys/signing, no order posting/cancelation, no broker, no execution, no paper integration.",
        ]
    )


def smart_wallet_build_snapshot_manifest(
    *,
    input_dir: str | Path,
    horizons: str = "60,300,900,3600",
    output_dir: str | Path | None = None,
) -> str:
    """Build required snapshot asset/window manifest from local smart-wallet trades."""
    input_path = Path(input_dir)
    output_path = Path(output_dir) if output_dir is not None else input_path
    trades = load_wallet_trades_csv(input_path / "smart_wallet_trades.csv")
    horizon_values = _parse_horizons(horizons)
    result = write_snapshot_manifest_bundle(trades, output_path, horizons_seconds=horizon_values)
    payload = result["payload"]
    paths = result["paths"]
    windows = payload.get("required_windows", []) or []
    return "\n".join(
        [
            "# Smart wallet required snapshot manifest (local/offline)",
            f"input_dir: {input_path}",
            f"output_dir: {output_path}",
            f"horizons: {','.join(str(item) for item in horizon_values)}",
            f"required_assets_count: {payload.get('required_assets_count', 0)}",
            f"required_window_start: {payload.get('required_window_start', '')}",
            f"required_window_end: {payload.get('required_window_end', '')}",
            "",
            "## Required assets and windows",
            *[f"- condition_id={row.get('condition_id', '')} asset={row.get('asset', '')} required={row.get('required_start_ts', '')} -> {row.get('required_end_ts', '')}" for row in windows],
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "Safety: local/report-only; no external APIs, no auth, no wallets/private keys/signing, no order posting/cancelation, no broker, no execution, no paper/live trading.",
        ]
    )


def smart_wallet_plan_snapshot_collection(
    *,
    input_dir: str | Path,
    horizons: str = "60,300,900,3600",
    output_dir: str | Path | None = None,
) -> str:
    """Write a report-only targeted snapshot collection plan. It does not collect."""
    input_path = Path(input_dir)
    output_path = Path(output_dir) if output_dir is not None else input_path
    trades = load_wallet_trades_csv(input_path / "smart_wallet_trades.csv")
    horizon_values = _parse_horizons(horizons)
    manifest = build_required_snapshot_manifest(trades, horizon_values)
    plan_path = write_snapshot_collection_plan(manifest, output_path, horizons_seconds=horizon_values)
    payload = {"required_assets_count": len(manifest.to_dict("records")) if hasattr(manifest, "to_dict") else 0}
    return "\n".join(
        [
            "# Smart wallet targeted snapshot collection plan (report-only)",
            f"input_dir: {input_path}",
            f"output_dir: {output_path}",
            f"horizons: {','.join(str(item) for item in horizon_values)}",
            f"required_assets_count: {payload.get('required_assets_count', 0)}",
            f"plan_md: `{plan_path}`",
            "Historical markouts cannot be reconstructed unless matching BBO snapshots were already collected.",
            "New forward collection only supports future trades after collection starts.",
            "Safety: plan-only; no external APIs, no collection, no auth, no wallets/private keys/signing, no orders/cancelations, no broker, no execution, no paper/live trading.",
        ]
    )


def _parse_horizons(horizons: str | list[int] | tuple[int, ...]) -> list[int]:
    if isinstance(horizons, str):
        raw_items: list[Any] = [item.strip() for item in horizons.split(",")]
    else:
        raw_items = list(horizons)
    parsed: list[int] = []
    for item in raw_items:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value > 0:
            parsed.append(value)
    return list(dict.fromkeys(parsed)) or [60, 300, 900, 3600]


def _safe_condition_short(condition_id: str) -> str:
    cleaned = "".join(char for char in str(condition_id) if char.isalnum())
    return (cleaned[:12] or "condition").lower()


def _utc_timestamp_for_path() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def polymarket_ws_stream(
    *,
    selection_mode: str = "top_quality_football",
    token_id: list[str] | None = None,
    max_tokens: int = 20,
    duration_seconds: float | None = None,
    max_messages: int | None = None,
    mock: bool = False,
    enable_reconciliation: bool | None = None,
    reconciliation_interval_seconds: float | None = None,
    candidate_lifecycle: bool = False,
    fair_value_csv: str | Path | None = None,
    ready_csv: str | Path | None = None,
    include_research_candidates: bool = False,
    min_edge_net: float | None = None,
    max_spread: float | None = None,
) -> str:
    """Observe public Polymarket market WebSocket data read-only. No user/auth channel."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    result = run_polymarket_ws_stream(
        selection_mode=selection_mode,
        token_ids=token_id or [],
        max_tokens=max_tokens,
        duration_seconds=duration_seconds,
        max_messages=max_messages,
        mock=mock,
        config=config,
        enable_reconciliation=enable_reconciliation,
        reconciliation_interval_seconds=reconciliation_interval_seconds,
        candidate_lifecycle=candidate_lifecycle,
        fair_value_csv=fair_value_csv,
        ready_csv=ready_csv,
        include_research_candidates=include_research_candidates,
        min_edge_net=min_edge_net,
        max_spread=max_spread,
    )
    metrics = result["metrics"]
    paths = result["paths"]
    states = result["states"]
    return "\n".join(
        [
            "# Polymarket WS stream (read-only)",
            f"mock: {mock}",
            f"selection_mode: {selection_mode}",
            f"mode_used: {result['selection'].get('mode_used')}",
            f"fallback_used: {result['selection'].get('fallback_used')}",
            *[f"{key}: {value}" for key, value in metrics.items()],
            f"tokens_considered: {len(result['selection'].get('selection_rows') or [])}",
            f"tokens_rejected: {sum(1 for row in (result['selection'].get('selection_rows') or []) if row.get('selection_status') != 'SELECTED')}",
            f"reconciliation_statuses: {_count_values(result.get('reconciliation_rows') or [], 'reconciliation_status')}",
            f"lifecycle_reason_counts: {_count_values(result.get('lifecycle_rows') or [], 'reason_if_not_ws')}",
            "",
            "## Per-token summary",
            _format_ws_states(states),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            *([f"error: {error}" for error in result.get("errors", [])] if result.get("errors") else []),
            "",
            "Safety: public market WebSocket + public REST /book only; no user/auth channel, no signing, no keys, no wallet, no orders, no broker, no paper execution.",
        ]
    )


def provider_real_lifecycle(
    *,
    provider: str = "the_odds_api",
    mock_provider: bool = False,
    sport_key: str = "soccer_epl",
    regions: str = "uk,eu",
    markets: str = "h2h,totals",
    odds_format: str = "decimal",
    bookmaker_selection_mode: str = "priority",
    market_limit: int = 500,
    orderbook_limit: int = 200,
    ws_duration_seconds: float = 60,
    ws_max_messages: int | None = None,
    max_tokens: int = 10,
    enable_reconciliation: bool = True,
    reconciliation_interval_seconds: float | None = None,
    review_csv: str | Path | None = None,
    include_research_candidates: bool = False,
    track_high_confidence: bool = False,
    fallback_executable: bool = True,
    min_edge_net: float | None = None,
    max_spread: float | None = None,
    dry_run: bool = True,
) -> str:
    """Run provider odds -> PM fair value -> WS lifecycle read-only."""
    config = _config_with_collection_overrides(load_effective_config(), universe_profile="football_only", football_only=True, sports_only=True)
    args = {
        "provider": provider,
        "mock_provider": mock_provider,
        "sport_key": sport_key,
        "regions": regions,
        "markets": markets,
        "odds_format": odds_format,
        "bookmaker_selection_mode": bookmaker_selection_mode,
        "market_limit": market_limit,
        "orderbook_limit": orderbook_limit,
        "ws_duration_seconds": ws_duration_seconds,
        "ws_max_messages": ws_max_messages,
        "max_tokens": max_tokens,
        "enable_reconciliation": enable_reconciliation,
        "reconciliation_interval_seconds": reconciliation_interval_seconds,
        "review_csv": str(review_csv) if review_csv else None,
        "include_research_candidates": include_research_candidates,
        "track_high_confidence": track_high_confidence,
        "fallback_executable": fallback_executable,
        "min_edge_net": min_edge_net,
        "max_spread": max_spread,
        "dry_run": dry_run,
    }
    try:
        result = run_provider_real_lifecycle(config, args)
    except MissingOddsAPIKeyError as exc:
        raise SystemExit(str(exc)) from exc
    metrics = result.metrics
    return "\n".join(
        [
            "# Provider real lifecycle (read-only)",
            f"provider_rows: {metrics.get('provider_rows')}",
            f"valid_groups: {metrics.get('valid_groups')}",
            f"pm_markets: {metrics.get('pm_markets')}",
            f"clean_pm_markets: {metrics.get('clean_pm_markets')}",
            f"high_confidence_matches: {metrics.get('high_confidence_matches')}",
            f"research_candidates: {metrics.get('research_candidates')}",
            f"eligible_for_paper: {metrics.get('eligible_for_paper')}",
            f"tokens_selected: {metrics.get('tokens_selected')}",
            f"selection_source_counts: {metrics.get('selection_source_counts')}",
            f"lifecycle_rows: {metrics.get('lifecycle_rows')}",
            f"lifecycle_still: {metrics.get('lifecycle_still')}",
            f"lifecycle_lost: {metrics.get('lifecycle_lost')}",
            f"paper_preview_counts: {metrics.get('paper_preview_counts')}",
            f"paper_preview_action_counts: {metrics.get('paper_preview_action_counts')}",
            f"stale_counts_by_type: {metrics.get('stale_counts_by_type')}",
            f"fresh_preview_count: {metrics.get('fresh_preview_count')}",
            f"book_freshness_source_counts: {metrics.get('book_freshness_source_counts')}",
            f"ws_last_update_age_seconds: {metrics.get('ws_last_update_age_seconds')}",
            f"rest_last_reconciliation_age_seconds: {metrics.get('rest_last_reconciliation_age_seconds')}",
            f"ws_messages: {metrics.get('ws_messages')}",
            f"ws_processed_events: {metrics.get('ws_processed_events')}",
            f"reconciliation_count: {metrics.get('reconciliation_count')}",
            f"reconciliation_status_counts: {metrics.get('reconciliation_status_counts')}",
            f"any_stale: {metrics.get('any_stale')}",
            "",
            "## Top lifecycle rows",
            _format_provider_lifecycle_rows(result.lifecycle_rows[:10]),
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in result.paths.items()],
            "",
            "Safety: provider odds + Polymarket public market data only; no trading, no orders, no wallet, no auth endpoints, no user WS, no signing, no broker, no paper execution.",
        ]
    )



def _format_rows(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "_No rows._"
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)

def _format_provider_lifecycle_rows(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No lifecycle rows._"
    columns = ["token_id", "selection_source", "current_ask", "current_buy_net_edge", "reason_if_not_ws", "lifecycle_mode", "paper_preview_reason", "net_edge_after_fee", "book_freshness_source_used"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _format_top_candidates(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No candidates._"
    columns = ["question", "outcome", "pm_line", "external_line", "best_bid", "best_ask", "implied_prob_devigged", "buy_net_edge", "sell_net_edge", "candidate_buy", "candidate_sell", "rejection_reason"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _format_ws_states(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_No token states._"
    columns = ["token_id", "best_bid", "best_ask", "spread", "depth_top", "update_count", "last_event_type", "status", "selection_reason"]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(column, ""))[:100].replace("|", "\\|") for column in columns) + " |")
    return "\n".join(lines)


def _count_values(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "")
        counts[value] = counts.get(value, 0) + 1
    return counts


def _parse_key_value_summary(output: str) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for line in output.splitlines():
        if ":" not in line or line.lstrip().startswith("-"):
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip().strip("`")
        if not key:
            continue
        try:
            parsed[key] = int(value)
        except ValueError:
            try:
                parsed[key] = float(value)
            except ValueError:
                parsed[key] = value
    return parsed


def _split_cli_csv(value: str | None) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _extract_path_from_output(output: str, label: str) -> str:
    prefix = f"- {label}:"
    for line in output.splitlines():
        if line.strip().startswith(prefix):
            return line.split(":", 1)[1].strip().strip("`")
    return ""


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

    @app.command("collect-football-odds")
    def typer_collect_football_odds(
        provider: str = typer.Option("the_odds_api", "--provider"),
        sport_key: str = typer.Option("soccer_epl", "--sport-key"),
        regions: str = typer.Option("uk,eu", "--regions"),
        markets: str = typer.Option("h2h,totals", "--markets"),
        odds_format: str = typer.Option("decimal", "--odds-format"),
        bookmakers: str | None = typer.Option(None, "--bookmakers"),
        bookmaker_priority: str | None = typer.Option(None, "--bookmaker-priority"),
        max_bookmakers_per_event: int | None = typer.Option(None, "--max-bookmakers-per-event"),
        bookmaker_selection_mode: str | None = typer.Option(None, "--bookmaker-selection-mode"),
        mock: bool = typer.Option(False, "--mock"),
    ) -> None:
        typer.echo(collect_football_odds(provider=provider, sport_key=sport_key, regions=regions, markets=markets, odds_format=odds_format, bookmakers=bookmakers, bookmaker_priority=bookmaker_priority, max_bookmakers_per_event=max_bookmakers_per_event, bookmaker_selection_mode=bookmaker_selection_mode, mock=mock))

    @app.command("list-odds-sports")
    def typer_list_odds_sports(provider: str = typer.Option("the_odds_api", "--provider"), filter: str = typer.Option("soccer", "--filter"), mock: bool = typer.Option(False, "--mock")) -> None:
        typer.echo(list_odds_sports(provider=provider, filter=filter, mock=mock))

    @app.command("collect-football-odds-multi")
    def typer_collect_football_odds_multi(provider: str = typer.Option("the_odds_api", "--provider"), sport_keys: str | None = typer.Option(None, "--sport-keys"), regions: str | None = typer.Option(None, "--regions"), markets: str | None = typer.Option(None, "--markets"), odds_format: str | None = typer.Option(None, "--odds-format"), bookmaker_selection_mode: str | None = typer.Option(None, "--bookmaker-selection-mode"), mock: bool = typer.Option(False, "--mock")) -> None:
        typer.echo(collect_football_odds_multi_cli(provider=provider, sport_keys=sport_keys, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, mock=mock))

    @app.command("list-esports-odds-sports")
    def typer_list_esports_odds_sports(provider: str = typer.Option("the_odds_api", "--provider"), mock: bool = typer.Option(False, "--mock")) -> None:
        typer.echo(list_esports_odds_sports(provider=provider, mock=mock))

    @app.command("collect-esports-markets")
    def typer_collect_esports_markets(market_limit: int = typer.Option(500, "--market-limit"), event_limit: int = typer.Option(500, "--event-limit"), orderbook_limit: int = typer.Option(200, "--orderbook-limit"), include_sports_metadata: bool = typer.Option(False, "--include-sports-metadata"), include_tags: bool = typer.Option(False, "--include-tags"), include_slug_seeds: bool = typer.Option(False, "--include-slug-seeds")) -> None:
        typer.echo(collect_esports_markets(market_limit=market_limit, event_limit=event_limit, orderbook_limit=orderbook_limit, include_sports_metadata=include_sports_metadata, include_tags=include_tags, include_slug_seeds=include_slug_seeds))

    @app.command("collect-esports-odds")
    def typer_collect_esports_odds(provider: str = typer.Option("the_odds_api", "--provider"), sport_keys: str = typer.Option("auto", "--sport-keys"), regions: str = typer.Option("uk,eu,us", "--regions"), markets: str = typer.Option("h2h,spreads,totals", "--markets"), odds_format: str = typer.Option("decimal", "--odds-format"), bookmaker_selection_mode: str = typer.Option("priority", "--bookmaker-selection-mode"), mock: bool = typer.Option(False, "--mock")) -> None:
        typer.echo(collect_esports_odds_cli(provider=provider, sport_keys=sport_keys, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, mock=mock))

    @app.command("esports-provider-options")
    def typer_esports_provider_options() -> None:
        typer.echo(esports_provider_options())

    @app.command("esports-provider-decision")
    def typer_esports_provider_decision(provider: str = typer.Option("the_odds_api", "--provider"), market_limit: int = typer.Option(500, "--market-limit"), event_limit: int = typer.Option(500, "--event-limit"), orderbook_limit: int = typer.Option(200, "--orderbook-limit"), mock: bool = typer.Option(False, "--mock")) -> None:
        typer.echo(esports_provider_decision(provider=provider, market_limit=market_limit, event_limit=event_limit, orderbook_limit=orderbook_limit, mock=mock))

    @app.command("esports-odds-template")
    def typer_esports_odds_template(market_limit: int = typer.Option(500, "--market-limit"), event_limit: int = typer.Option(500, "--event-limit"), orderbook_limit: int = typer.Option(200, "--orderbook-limit"), output: Path | None = typer.Option(None, "--output")) -> None:
        typer.echo(esports_odds_template(market_limit=market_limit, event_limit=event_limit, orderbook_limit=orderbook_limit, output=output))

    @app.command("esports-provider-evaluate")
    def typer_esports_provider_evaluate(providers: str = typer.Option("oddspapi,opticodds,pandascore,abios", "--providers"), games: str = typer.Option("counter_strike,league_of_legends,dota2,valorant", "--games"), markets: str = typer.Option("series_winner,map_winner,total_maps,map_handicap", "--markets"), mock_if_no_key: bool = typer.Option(False, "--mock-if-no-key")) -> None:
        typer.echo(esports_provider_evaluate_cli(providers=providers, games=games, markets=markets, mock_if_no_key=mock_if_no_key))

    @app.command("collect-esports-odds-auto")
    def typer_collect_esports_odds_auto(provider: str = typer.Option("auto", "--provider"), games: str = typer.Option("counter_strike,league_of_legends,dota2,valorant", "--games"), markets: str = typer.Option("series_winner,map_winner,total_maps,map_handicap", "--markets"), mock_if_no_key: bool = typer.Option(False, "--mock-if-no-key")) -> None:
        typer.echo(collect_esports_odds_auto_cli(provider=provider, games=games, markets=markets, mock_if_no_key=mock_if_no_key))

    @app.command("esports-provider-overlap")
    def typer_esports_provider_overlap(provider_odds_csv: Path = typer.Option(Path("data/processed/esports/esports_odds_auto_latest.csv"), "--provider-odds-csv"), pm_esports_csv: str = typer.Option("latest", "--pm-esports-csv"), allow_mock_fair_value_for_tests: bool = typer.Option(False, "--allow-mock-fair-value-for-tests")) -> None:
        typer.echo(esports_provider_overlap_cli(provider_odds_csv=provider_odds_csv, pm_esports_csv=pm_esports_csv, allow_mock_fair_value_for_tests=allow_mock_fair_value_for_tests))

    @app.command("esports-provider-lifecycle")
    def typer_esports_provider_lifecycle(provider: str = typer.Option("the_odds_api", "--provider"), sport_keys: str = typer.Option("auto", "--sport-keys"), games: str | None = typer.Option(None, "--games"), regions: str = typer.Option("uk,eu,us", "--regions"), markets: str = typer.Option("h2h,spreads,totals", "--markets"), odds_format: str = typer.Option("decimal", "--odds-format"), bookmaker_selection_mode: str = typer.Option("priority", "--bookmaker-selection-mode"), market_limit: int = typer.Option(500, "--market-limit"), orderbook_limit: int = typer.Option(200, "--orderbook-limit"), ws_duration_seconds: float = typer.Option(0, "--ws-duration-seconds"), mock: bool = typer.Option(False, "--mock"), mock_if_no_key: bool = typer.Option(False, "--mock-if-no-key")) -> None:
        typer.echo(esports_provider_lifecycle(provider=provider, sport_keys=sport_keys, games=games, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, market_limit=market_limit, orderbook_limit=orderbook_limit, ws_duration_seconds=ws_duration_seconds, mock=mock, mock_if_no_key=mock_if_no_key))

    @app.command("provider-real-lifecycle-multi")
    def typer_provider_real_lifecycle_multi(provider: str = typer.Option("the_odds_api", "--provider"), mock_provider: bool = typer.Option(False, "--mock-provider"), sport_keys: str | None = typer.Option(None, "--sport-keys"), regions: str | None = typer.Option(None, "--regions"), markets: str | None = typer.Option(None, "--markets"), odds_format: str | None = typer.Option(None, "--odds-format"), bookmaker_selection_mode: str | None = typer.Option(None, "--bookmaker-selection-mode"), market_limit: int = typer.Option(1000, "--market-limit"), orderbook_limit: int = typer.Option(500, "--orderbook-limit"), ws_duration_seconds: float = typer.Option(0, "--ws-duration-seconds"), ws_max_messages: int | None = typer.Option(None, "--ws-max-messages"), max_tokens: int = typer.Option(20, "--max-tokens"), reconciliation: bool = typer.Option(True, "--enable-reconciliation/--disable-reconciliation"), reconciliation_interval_seconds: float | None = typer.Option(None, "--reconciliation-interval-seconds"), review_csv: Path | None = typer.Option(None, "--review-csv"), include_research_candidates: bool = typer.Option(False, "--include-research-candidates"), track_high_confidence: bool = typer.Option(True, "--track-high-confidence/--no-track-high-confidence"), fallback_executable: bool = typer.Option(False, "--fallback-executable/--no-fallback-executable"), min_edge_net: float | None = typer.Option(None, "--min-edge-net"), max_spread: float | None = typer.Option(None, "--max-spread"), dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run")) -> None:
        typer.echo(provider_real_lifecycle_multi(provider=provider, mock_provider=mock_provider, sport_keys=sport_keys, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, market_limit=market_limit, orderbook_limit=orderbook_limit, ws_duration_seconds=ws_duration_seconds, ws_max_messages=ws_max_messages, max_tokens=max_tokens, enable_reconciliation=reconciliation, reconciliation_interval_seconds=reconciliation_interval_seconds, review_csv=review_csv, include_research_candidates=include_research_candidates, track_high_confidence=track_high_confidence, fallback_executable=fallback_executable, min_edge_net=min_edge_net, max_spread=max_spread, dry_run=dry_run))

    @app.command("multi-league-research-loop")
    def typer_multi_league_research_loop(provider: str = typer.Option("the_odds_api", "--provider"), mock_provider: bool = typer.Option(False, "--mock-provider"), sport_keys: str | None = typer.Option(None, "--sport-keys"), regions: str | None = typer.Option(None, "--regions"), markets: str | None = typer.Option(None, "--markets"), odds_format: str | None = typer.Option(None, "--odds-format"), bookmaker_selection_mode: str | None = typer.Option(None, "--bookmaker-selection-mode"), market_limit: int = typer.Option(1000, "--market-limit"), orderbook_limit: int = typer.Option(500, "--orderbook-limit"), iterations: int = typer.Option(1, "--iterations"), interval_seconds: float = typer.Option(300, "--interval-seconds"), ws_duration_seconds: float = typer.Option(0, "--ws-duration-seconds"), ws_max_messages: int | None = typer.Option(None, "--ws-max-messages"), max_tokens: int = typer.Option(25, "--max-tokens"), reconciliation: bool = typer.Option(True, "--enable-reconciliation/--disable-reconciliation"), reconciliation_interval_seconds: float | None = typer.Option(None, "--reconciliation-interval-seconds"), skip_sleep_for_test: bool = typer.Option(False, "--skip-sleep-for-test"), continue_on_error: bool = typer.Option(True, "--continue-on-error/--stop-on-error"), review_csv: Path | None = typer.Option(None, "--review-csv"), include_research_candidates: bool = typer.Option(False, "--include-research-candidates"), track_high_confidence: bool = typer.Option(True, "--track-high-confidence/--no-track-high-confidence"), fallback_executable: bool = typer.Option(True, "--fallback-executable/--no-fallback-executable")) -> None:
        typer.echo(multi_league_research_loop(provider=provider, mock_provider=mock_provider, sport_keys=sport_keys, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, market_limit=market_limit, orderbook_limit=orderbook_limit, iterations=iterations, interval_seconds=interval_seconds, ws_duration_seconds=ws_duration_seconds, ws_max_messages=ws_max_messages, max_tokens=max_tokens, enable_reconciliation=reconciliation, reconciliation_interval_seconds=reconciliation_interval_seconds, skip_sleep_for_test=skip_sleep_for_test, continue_on_error=continue_on_error, review_csv=review_csv, include_research_candidates=include_research_candidates, track_high_confidence=track_high_confidence, fallback_executable=fallback_executable))


    @app.command("smart-wallet-market")
    def typer_smart_wallet_market(
        condition_id: str = typer.Option(..., "--condition-id"),
        top_wallets: int = typer.Option(50, "--top-wallets"),
        sort_by: str = typer.Option("TOTAL_PNL", "--sort-by"),
        include_trades: bool = typer.Option(True, "--include-trades/--no-include-trades"),
        taker_only: bool = typer.Option(True, "--taker-only/--no-taker-only"),
        output_dir: Path = typer.Option(Path("data/reports/smart_wallets"), "--output-dir"),
        max_position_pages: int = typer.Option(3, "--max-position-pages"),
        position_page_size: int = typer.Option(500, "--position-page-size"),
        trade_page_size: int = typer.Option(1000, "--trade-page-size"),
        max_trades_per_wallet: int = typer.Option(1000, "--max-trades-per-wallet"),
        max_trade_pages_per_wallet: int = typer.Option(1, "--max-trade-pages-per-wallet"),
        sleep_seconds: float = typer.Option(0.0, "--sleep-seconds"),
        allow_large_scan: bool = typer.Option(False, "--allow-large-scan"),
        use_cache: bool = typer.Option(False, "--use-cache/--no-use-cache"),
        cache_dir: Path = typer.Option(Path("data/cache/smart_wallets"), "--cache-dir"),
        with_markouts: bool = typer.Option(False, "--with-markouts"),
        horizons: str = typer.Option("60,300,900,3600", "--horizons"),
        price_source: str = typer.Option("auto", "--price-source"),
        max_snapshot_lag_seconds: int = typer.Option(120, "--max-snapshot-lag-seconds"),
        wallet_source: str = typer.Option("auto", "--wallet-source"),
        max_market_trade_pages: int = typer.Option(3, "--max-market-trade-pages"),
        max_market_trades: int = typer.Option(3000, "--max-market-trades"),
    ) -> None:
        typer.echo(smart_wallet_market(condition_id=condition_id, top_wallets=top_wallets, sort_by=sort_by, include_trades=include_trades, taker_only=taker_only, output_dir=output_dir, max_position_pages=max_position_pages, position_page_size=position_page_size, trade_page_size=trade_page_size, max_trades_per_wallet=max_trades_per_wallet, max_trade_pages_per_wallet=max_trade_pages_per_wallet, sleep_seconds=sleep_seconds, allow_large_scan=allow_large_scan, use_cache=use_cache, cache_dir=cache_dir, with_markouts=with_markouts, horizons=horizons, price_source=price_source, max_snapshot_lag_seconds=max_snapshot_lag_seconds, wallet_source=wallet_source, max_market_trade_pages=max_market_trade_pages, max_market_trades=max_market_trades))

    @app.command("smart-wallet-markouts")
    def typer_smart_wallet_markouts(
        input_dir: Path = typer.Option(..., "--input-dir"),
        condition_id: str = typer.Option(..., "--condition-id"),
        price_source: str = typer.Option("auto", "--price-source"),
        horizons: str = typer.Option("60,300,900,3600", "--horizons"),
        max_snapshot_lag_seconds: int = typer.Option(120, "--max-snapshot-lag-seconds"),
        output_dir: Path | None = typer.Option(None, "--output-dir"),
    ) -> None:
        typer.echo(smart_wallet_markouts(input_dir=input_dir, condition_id=condition_id, price_source=price_source, horizons=horizons, max_snapshot_lag_seconds=max_snapshot_lag_seconds, output_dir=output_dir))

    @app.command("smart-wallet-systematics")
    def typer_smart_wallet_systematics(
        input_dir: Path = typer.Option(..., "--input-dir"),
        output_dir: Path | None = typer.Option(None, "--output-dir"),
        min_trades: int = typer.Option(5, "--min-trades"),
    ) -> None:
        typer.echo(smart_wallet_systematics(input_dir=input_dir, output_dir=output_dir, min_trades=min_trades))

    @app.command("smart-wallet-snapshot-diagnose")
    def typer_smart_wallet_snapshot_diagnose(
        input_dir: Path = typer.Option(..., "--input-dir"),
        condition_id: str | None = typer.Option(None, "--condition-id"),
        price_source: str = typer.Option("auto", "--price-source"),
        output_dir: Path | None = typer.Option(None, "--output-dir"),
    ) -> None:
        typer.echo(smart_wallet_snapshot_diagnose(input_dir=input_dir, condition_id=condition_id, price_source=price_source, output_dir=output_dir))

    @app.command("smart-wallet-build-snapshot-manifest")
    def typer_smart_wallet_build_snapshot_manifest(
        input_dir: Path = typer.Option(..., "--input-dir"),
        horizons: str = typer.Option("60,300,900,3600", "--horizons"),
        output_dir: Path | None = typer.Option(None, "--output-dir"),
    ) -> None:
        typer.echo(smart_wallet_build_snapshot_manifest(input_dir=input_dir, horizons=horizons, output_dir=output_dir))

    @app.command("smart-wallet-plan-snapshot-collection")
    def typer_smart_wallet_plan_snapshot_collection(
        input_dir: Path = typer.Option(..., "--input-dir"),
        horizons: str = typer.Option("60,300,900,3600", "--horizons"),
        output_dir: Path | None = typer.Option(None, "--output-dir"),
    ) -> None:
        typer.echo(smart_wallet_plan_snapshot_collection(input_dir=input_dir, horizons=horizons, output_dir=output_dir))


    @app.command("scan-near-certain")
    def scan_near_certain_cmd(market_limit: int = 3000, orderbook_limit: int = 500, min_price: float = 0.97, max_price: float = 0.995, min_volume: float = 10000.0, max_days_to_expiry: float = 14.0, min_net_return: float = 0.005, disable_cache: bool = False, dedupe_window_hours: float = 48.0, full_scan: bool = typer.Option(False, "--full-scan"), max_pages: int | None = typer.Option(None, "--max-pages"), page_size: int = typer.Option(100, "--page-size"), rate_limit_sleep_ms: int = typer.Option(0, "--rate-limit-sleep-ms"), mock: bool = False) -> None:
        print(scan_near_certain(market_limit=market_limit, orderbook_limit=orderbook_limit, min_price=min_price, max_price=max_price, min_volume=min_volume, max_days_to_expiry=max_days_to_expiry, min_net_return=min_net_return, disable_cache=disable_cache, dedupe_window_hours=dedupe_window_hours, full_scan=full_scan, max_pages=max_pages, page_size=page_size, rate_limit_sleep_ms=rate_limit_sleep_ms, mock=mock))

    @app.command("near-certain-loop")
    def near_certain_loop_cmd(iterations: int = 6, interval_seconds: float = 1800.0, market_limit: int = 3000, orderbook_limit: int = 500, min_price: float = 0.97, max_price: float = 0.995, min_volume: float = 10000.0, max_days_to_expiry: float = 14.0, min_net_return: float = 0.005, disable_cache: bool = False, dedupe_window_hours: float = 48.0, full_scan: bool = typer.Option(False, "--full-scan"), max_pages: int | None = typer.Option(None, "--max-pages"), page_size: int = typer.Option(100, "--page-size"), rate_limit_sleep_ms: int = typer.Option(0, "--rate-limit-sleep-ms"), mock: bool = False) -> None:
        print(near_certain_loop(iterations=iterations, interval_seconds=interval_seconds, market_limit=market_limit, orderbook_limit=orderbook_limit, min_price=min_price, max_price=max_price, min_volume=min_volume, max_days_to_expiry=max_days_to_expiry, min_net_return=min_net_return, disable_cache=disable_cache, dedupe_window_hours=dedupe_window_hours, full_scan=full_scan, max_pages=max_pages, page_size=page_size, rate_limit_sleep_ms=rate_limit_sleep_ms, mock=mock))

    @app.command("near-certain-watch")
    def near_certain_watch_cmd(iterations: int = 12, interval_seconds: float = 300.0, market_limit: int = 3000, orderbook_limit: int = 500, min_price: float = 0.97, max_price: float = 0.995, min_volume: float = 10000.0, max_days_to_expiry: float = 14.0, min_net_return: float = 0.005, run_forever: bool = False, duration_minutes: float | None = None, duration_seconds: float | None = None, iterations_explicit_priority: bool = False, session_name: str = "local-watch", refresh_terminal: bool = typer.Option(False, "--refresh-terminal/--no-refresh-terminal"), clear_screen: bool = typer.Option(False, "--clear-screen/--no-clear-screen"), print_top_n: int = 10, only_new: bool = False, disable_cache: bool = False, cache_window_hours: float = 48.0, save_rejected: bool = False, show_rejections: bool = typer.Option(True, "--show-rejections/--no-show-rejections"), show_deltas: bool = typer.Option(True, "--show-deltas/--no-show-deltas"), show_health: bool = typer.Option(True, "--show-health/--no-show-health"), show_final_table: bool = typer.Option(True, "--show-final-table/--no-show-final-table"), export_session_summary: bool = typer.Option(True, "--export-session-summary/--no-export-session-summary"), status_every_seconds: float = 0.0, compact: bool = False, verbose: bool = False, sleep_jitter_seconds: float = 0.0, continue_on_error: bool = typer.Option(True, "--continue-on-error/--no-continue-on-error"), full_scan: bool = typer.Option(False, "--full-scan"), max_pages: int | None = typer.Option(None, "--max-pages"), page_size: int = typer.Option(100, "--page-size"), rate_limit_sleep_ms: int = typer.Option(0, "--rate-limit-sleep-ms"), rejected_examples_per_reason: int = typer.Option(10, "--rejected-examples-per-reason"), show_alpha_families: bool = typer.Option(False, "--show-alpha-families"), show_sensitivity_summary: bool = typer.Option(False, "--show-sensitivity-summary"), mock: bool = False) -> None:
        print(near_certain_watch(iterations=iterations, interval_seconds=interval_seconds, market_limit=market_limit, orderbook_limit=orderbook_limit, min_price=min_price, max_price=max_price, min_volume=min_volume, max_days_to_expiry=max_days_to_expiry, min_net_return=min_net_return, run_forever=run_forever, duration_minutes=duration_minutes, duration_seconds=duration_seconds, iterations_explicit_priority=iterations_explicit_priority, session_name=session_name, refresh_terminal=refresh_terminal, clear_screen=clear_screen, print_top_n=print_top_n, only_new=only_new, disable_cache=disable_cache, cache_window_hours=cache_window_hours, save_rejected=save_rejected, show_rejections=show_rejections, show_deltas=show_deltas, show_health=show_health, show_final_table=show_final_table, export_session_summary=export_session_summary, status_every_seconds=status_every_seconds, compact=compact, verbose=verbose, sleep_jitter_seconds=sleep_jitter_seconds, continue_on_error=continue_on_error, full_scan=full_scan, max_pages=max_pages, page_size=page_size, rate_limit_sleep_ms=rate_limit_sleep_ms, rejected_examples_per_reason=rejected_examples_per_reason, show_alpha_families=show_alpha_families, show_sensitivity_summary=show_sensitivity_summary, mock=mock))

    @app.command("football-odds-coverage")
    def typer_football_odds_coverage(
        odds_csv: Path = typer.Option(Path("data/processed/external_odds/the_odds_api_football_odds_latest.csv"), "--odds-csv"),
    ) -> None:
        typer.echo(football_odds_coverage(odds_csv))

    @app.command("diagnose-football-provider-matching")
    def typer_diagnose_football_provider_matching(
        manual_odds_csv: Path | None = typer.Option(None, "--manual-odds-csv"),
        provider_odds_csv: Path = typer.Option(Path("data/processed/external_odds/the_odds_api_football_odds_latest.csv"), "--provider-odds-csv"),
        pm_markets: str = typer.Option("latest", "--pm-markets"),
        pm_orderbooks: str = typer.Option("latest", "--pm-orderbooks"),
        fair_value_csv: Path | None = typer.Option(None, "--fair-value-csv"),
        output_dir: Path = typer.Option(Path("data/reports/football_only"), "--output-dir"),
        max_time_diff_minutes: int = typer.Option(180, "--max-time-diff-minutes"),
        alias_suggestions: bool = typer.Option(True, "--alias-suggestions/--no-alias-suggestions"),
        include_row_level: bool = typer.Option(True, "--include-row-level/--no-include-row-level"),
    ) -> None:
        typer.echo(
            diagnose_football_provider_matching(
                manual_odds_csv=manual_odds_csv,
                provider_odds_csv=provider_odds_csv,
                pm_markets=pm_markets,
                pm_orderbooks=pm_orderbooks,
                fair_value_csv=fair_value_csv,
                output_dir=output_dir,
                max_time_diff_minutes=max_time_diff_minutes,
                alias_suggestions=alias_suggestions,
                include_row_level=include_row_level,
            )
        )

    @app.command("football-provider-dry-run")
    def typer_football_provider_dry_run(
        provider: str = typer.Option("the_odds_api", "--provider"),
        sport_key: str = typer.Option("soccer_epl", "--sport-key"),
        regions: str = typer.Option("uk,eu", "--regions"),
        markets: str = typer.Option("h2h,totals", "--markets"),
        odds_format: str = typer.Option("decimal", "--odds-format"),
        bookmakers: str | None = typer.Option(None, "--bookmakers"),
        bookmaker_priority: str | None = typer.Option(None, "--bookmaker-priority"),
        max_bookmakers_per_event: int | None = typer.Option(None, "--max-bookmakers-per-event"),
        bookmaker_selection_mode: str | None = typer.Option(None, "--bookmaker-selection-mode"),
        mock: bool = typer.Option(False, "--mock"),
    ) -> None:
        typer.echo(football_provider_dry_run(provider=provider, sport_key=sport_key, regions=regions, markets=markets, odds_format=odds_format, bookmakers=bookmakers, bookmaker_priority=bookmaker_priority, max_bookmakers_per_event=max_bookmakers_per_event, bookmaker_selection_mode=bookmaker_selection_mode, mock=mock))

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
        review_csv: Path | None = typer.Option(None, "--review-csv"),
    ) -> None:
        typer.echo(football_fair_value(odds_csv, review_csv=review_csv))

    @app.command("prepare-football-paper-review")
    def typer_prepare_football_paper_review(
        fair_value_csv: Path = typer.Option(Path("data/processed/external_fair_value/external_fair_value_football_latest.csv"), "--fair-value-csv"),
        output: Path = typer.Option(Path("data/manual_odds/football_candidate_review_approved_v1.csv"), "--output"),
    ) -> None:
        typer.echo(prepare_football_paper_review(fair_value_csv, output=output))

    @app.command("football-candidate-log")
    def typer_football_candidate_log(
        ready_csv: Path = typer.Option(Path("data/reports/football_only/football_ready_for_paper_latest.csv"), "--ready-csv"),
        odds_csv: Path | None = typer.Option(None, "--odds-csv"),
        review_csv: Path | None = typer.Option(None, "--review-csv"),
        iterations: int = typer.Option(1, "--iterations"),
        interval_seconds: float = typer.Option(0.0, "--interval-seconds"),
    ) -> None:
        typer.echo(football_candidate_log(ready_csv, odds_csv=odds_csv, review_csv=review_csv, iterations=iterations, interval_seconds=interval_seconds))

    @app.command("audit-football-candidates")
    def typer_audit_football_candidates(
        fair_value_csv: Path = typer.Option(Path("data/processed/external_fair_value/external_fair_value_football_latest.csv"), "--fair-value-csv"),
    ) -> None:
        typer.echo(audit_football_candidates_cli(fair_value_csv))

    @app.command("polymarket-ws-stream")
    def typer_polymarket_ws_stream(
        selection_mode: str = typer.Option("top_quality_football", "--selection-mode"),
        token_id: list[str] | None = typer.Option(None, "--token-id"),
        max_tokens: int = typer.Option(20, "--max-tokens"),
        duration_seconds: float | None = typer.Option(None, "--duration-seconds"),
        max_messages: int | None = typer.Option(None, "--max-messages"),
        mock: bool = typer.Option(False, "--mock"),
        reconciliation: bool | None = typer.Option(None, "--enable-reconciliation/--disable-reconciliation"),
        reconciliation_interval_seconds: float | None = typer.Option(None, "--reconciliation-interval-seconds"),
        candidate_lifecycle: bool = typer.Option(False, "--candidate-lifecycle"),
        fair_value_csv: Path | None = typer.Option(None, "--fair-value-csv"),
        ready_csv: Path | None = typer.Option(None, "--ready-csv"),
        include_research_candidates: bool = typer.Option(False, "--include-research-candidates"),
        min_edge_net: float | None = typer.Option(None, "--min-edge-net"),
        max_spread: float | None = typer.Option(None, "--max-spread"),
    ) -> None:
        typer.echo(polymarket_ws_stream(selection_mode=selection_mode, token_id=token_id, max_tokens=max_tokens, duration_seconds=duration_seconds, max_messages=max_messages, mock=mock, enable_reconciliation=reconciliation, reconciliation_interval_seconds=reconciliation_interval_seconds, candidate_lifecycle=candidate_lifecycle, fair_value_csv=fair_value_csv, ready_csv=ready_csv, include_research_candidates=include_research_candidates, min_edge_net=min_edge_net, max_spread=max_spread))

    @app.command("provider-real-lifecycle")
    def typer_provider_real_lifecycle(
        provider: str = typer.Option("the_odds_api", "--provider"),
        mock_provider: bool = typer.Option(False, "--mock-provider"),
        sport_key: str = typer.Option("soccer_epl", "--sport-key"),
        regions: str = typer.Option("uk,eu", "--regions"),
        markets: str = typer.Option("h2h,totals", "--markets"),
        odds_format: str = typer.Option("decimal", "--odds-format"),
        bookmaker_selection_mode: str = typer.Option("priority", "--bookmaker-selection-mode"),
        market_limit: int = typer.Option(500, "--market-limit"),
        orderbook_limit: int = typer.Option(200, "--orderbook-limit"),
        ws_duration_seconds: float = typer.Option(60.0, "--ws-duration-seconds"),
        ws_max_messages: int | None = typer.Option(None, "--ws-max-messages"),
        max_tokens: int = typer.Option(10, "--max-tokens"),
        reconciliation: bool = typer.Option(True, "--enable-reconciliation/--disable-reconciliation"),
        reconciliation_interval_seconds: float | None = typer.Option(None, "--reconciliation-interval-seconds"),
        review_csv: Path | None = typer.Option(None, "--review-csv"),
        include_research_candidates: bool = typer.Option(False, "--include-research-candidates"),
        track_high_confidence: bool = typer.Option(False, "--track-high-confidence"),
        fallback_executable: bool = typer.Option(True, "--fallback-executable/--no-fallback-executable"),
        min_edge_net: float | None = typer.Option(None, "--min-edge-net"),
        max_spread: float | None = typer.Option(None, "--max-spread"),
        dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
    ) -> None:
        typer.echo(provider_real_lifecycle(provider=provider, mock_provider=mock_provider, sport_key=sport_key, regions=regions, markets=markets, odds_format=odds_format, bookmaker_selection_mode=bookmaker_selection_mode, market_limit=market_limit, orderbook_limit=orderbook_limit, ws_duration_seconds=ws_duration_seconds, ws_max_messages=ws_max_messages, max_tokens=max_tokens, enable_reconciliation=reconciliation, reconciliation_interval_seconds=reconciliation_interval_seconds, review_csv=review_csv, include_research_candidates=include_research_candidates, track_high_confidence=track_high_confidence, fallback_executable=fallback_executable, min_edge_net=min_edge_net, max_spread=max_spread, dry_run=dry_run))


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
    p_collect_football_odds = sub.add_parser("collect-football-odds")
    p_collect_football_odds.add_argument("--provider", default="the_odds_api")
    p_collect_football_odds.add_argument("--sport-key", default="soccer_epl")
    p_collect_football_odds.add_argument("--regions", default="uk,eu")
    p_collect_football_odds.add_argument("--markets", default="h2h,totals")
    p_collect_football_odds.add_argument("--odds-format", default="decimal")
    p_collect_football_odds.add_argument("--bookmakers", default=None)
    p_collect_football_odds.add_argument("--bookmaker-priority", default=None)
    p_collect_football_odds.add_argument("--max-bookmakers-per-event", type=int, default=None)
    p_collect_football_odds.add_argument("--bookmaker-selection-mode", default=None)
    p_collect_football_odds.add_argument("--mock", action="store_true")
    p_list_sports = sub.add_parser("list-odds-sports")
    p_list_sports.add_argument("--provider", default="the_odds_api")
    p_list_sports.add_argument("--filter", default="soccer")
    p_list_sports.add_argument("--mock", action="store_true")
    p_list_esports = sub.add_parser("list-esports-odds-sports")
    p_list_esports.add_argument("--provider", default="the_odds_api")
    p_list_esports.add_argument("--mock", action="store_true")
    p_collect_esports_markets = sub.add_parser("collect-esports-markets")
    p_collect_esports_markets.add_argument("--market-limit", type=int, default=500)
    p_collect_esports_markets.add_argument("--event-limit", type=int, default=500)
    p_collect_esports_markets.add_argument("--orderbook-limit", type=int, default=200)
    p_collect_esports_markets.add_argument("--include-sports-metadata", action="store_true")
    p_collect_esports_markets.add_argument("--include-tags", action="store_true")
    p_collect_esports_markets.add_argument("--include-slug-seeds", action="store_true")
    p_collect_esports_odds = sub.add_parser("collect-esports-odds")
    p_collect_esports_odds.add_argument("--provider", default="the_odds_api")
    p_collect_esports_odds.add_argument("--sport-keys", default="auto")
    p_collect_esports_odds.add_argument("--regions", default="uk,eu,us")
    p_collect_esports_odds.add_argument("--markets", default="h2h,spreads,totals")
    p_collect_esports_odds.add_argument("--odds-format", default="decimal")
    p_collect_esports_odds.add_argument("--bookmaker-selection-mode", default="priority")
    p_collect_esports_odds.add_argument("--mock", action="store_true")
    p_esports_options = sub.add_parser("esports-provider-options")
    p_esports_decision = sub.add_parser("esports-provider-decision")
    p_esports_decision.add_argument("--provider", default="the_odds_api")
    p_esports_decision.add_argument("--market-limit", type=int, default=500)
    p_esports_decision.add_argument("--event-limit", type=int, default=500)
    p_esports_decision.add_argument("--orderbook-limit", type=int, default=200)
    p_esports_decision.add_argument("--mock", action="store_true")
    p_esports_template = sub.add_parser("esports-odds-template")
    p_esports_template.add_argument("--market-limit", type=int, default=500)
    p_esports_template.add_argument("--event-limit", type=int, default=500)
    p_esports_template.add_argument("--orderbook-limit", type=int, default=200)
    p_esports_template.add_argument("--output", default=None)
    p_esports_eval = sub.add_parser("esports-provider-evaluate")
    p_esports_eval.add_argument("--providers", default="oddspapi,opticodds,pandascore,abios")
    p_esports_eval.add_argument("--games", default="counter_strike,league_of_legends,dota2,valorant")
    p_esports_eval.add_argument("--markets", default="series_winner,map_winner,total_maps,map_handicap")
    p_esports_eval.add_argument("--mock-if-no-key", action="store_true")
    p_esports_odds_auto = sub.add_parser("collect-esports-odds-auto")
    p_esports_odds_auto.add_argument("--provider", default="auto")
    p_esports_odds_auto.add_argument("--games", default="counter_strike,league_of_legends,dota2,valorant")
    p_esports_odds_auto.add_argument("--markets", default="series_winner,map_winner,total_maps,map_handicap")
    p_esports_odds_auto.add_argument("--mock-if-no-key", action="store_true")
    p_esports_overlap = sub.add_parser("esports-provider-overlap")
    p_esports_overlap.add_argument("--provider-odds-csv", default="data/processed/esports/esports_odds_auto_latest.csv")
    p_esports_overlap.add_argument("--pm-esports-csv", default="latest")
    p_esports_overlap.add_argument("--allow-mock-fair-value-for-tests", action="store_true")
    p_esports_lifecycle = sub.add_parser("esports-provider-lifecycle")
    p_esports_lifecycle.add_argument("--provider", default="the_odds_api")
    p_esports_lifecycle.add_argument("--sport-keys", default="auto")
    p_esports_lifecycle.add_argument("--games", default=None)
    p_esports_lifecycle.add_argument("--regions", default="uk,eu,us")
    p_esports_lifecycle.add_argument("--markets", default="h2h,spreads,totals")
    p_esports_lifecycle.add_argument("--odds-format", default="decimal")
    p_esports_lifecycle.add_argument("--bookmaker-selection-mode", default="priority")
    p_esports_lifecycle.add_argument("--market-limit", type=int, default=500)
    p_esports_lifecycle.add_argument("--orderbook-limit", type=int, default=200)
    p_esports_lifecycle.add_argument("--ws-duration-seconds", type=float, default=0)
    p_esports_lifecycle.add_argument("--mock", action="store_true")
    p_esports_lifecycle.add_argument("--mock-if-no-key", action="store_true")
    p_multi = sub.add_parser("collect-football-odds-multi")
    p_multi.add_argument("--provider", default="the_odds_api")
    p_multi.add_argument("--sport-keys", default=None)
    p_multi.add_argument("--regions", default=None)
    p_multi.add_argument("--markets", default=None)
    p_multi.add_argument("--odds-format", default=None)
    p_multi.add_argument("--bookmaker-selection-mode", default=None)
    p_multi.add_argument("--mock", action="store_true")
    p_multi_lifecycle = sub.add_parser("provider-real-lifecycle-multi")
    p_multi_lifecycle.add_argument("--provider", default="the_odds_api")
    p_multi_lifecycle.add_argument("--mock-provider", action="store_true")
    p_multi_lifecycle.add_argument("--sport-keys", default=None)
    p_multi_lifecycle.add_argument("--regions", default=None)
    p_multi_lifecycle.add_argument("--markets", default=None)
    p_multi_lifecycle.add_argument("--odds-format", default=None)
    p_multi_lifecycle.add_argument("--bookmaker-selection-mode", default=None)
    p_multi_lifecycle.add_argument("--market-limit", type=int, default=1000)
    p_multi_lifecycle.add_argument("--orderbook-limit", type=int, default=500)
    p_multi_lifecycle.add_argument("--ws-duration-seconds", type=float, default=0)
    p_multi_lifecycle.add_argument("--ws-max-messages", type=int, default=None)
    p_multi_lifecycle.add_argument("--max-tokens", type=int, default=20)
    p_multi_lifecycle.add_argument("--enable-reconciliation", action=argparse.BooleanOptionalAction, default=True)
    p_multi_lifecycle.add_argument("--reconciliation-interval-seconds", type=float, default=None)
    p_multi_lifecycle.add_argument("--review-csv", default=None)
    p_multi_lifecycle.add_argument("--include-research-candidates", action="store_true")
    p_multi_lifecycle.add_argument("--track-high-confidence", action=argparse.BooleanOptionalAction, default=True)
    p_multi_lifecycle.add_argument("--fallback-executable", action=argparse.BooleanOptionalAction, default=False)
    p_multi_lifecycle.add_argument("--min-edge-net", type=float, default=None)
    p_multi_lifecycle.add_argument("--max-spread", type=float, default=None)
    p_multi_lifecycle.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    p_loop = sub.add_parser("multi-league-research-loop")
    p_loop.add_argument("--provider", default="the_odds_api")
    p_loop.add_argument("--mock-provider", action="store_true")
    p_loop.add_argument("--sport-keys", default=None)
    p_loop.add_argument("--regions", default=None)
    p_loop.add_argument("--markets", default=None)
    p_loop.add_argument("--odds-format", default=None)
    p_loop.add_argument("--bookmaker-selection-mode", default=None)
    p_loop.add_argument("--market-limit", type=int, default=1000)
    p_loop.add_argument("--orderbook-limit", type=int, default=500)
    p_loop.add_argument("--iterations", type=int, default=1)
    p_loop.add_argument("--interval-seconds", type=float, default=300)
    p_loop.add_argument("--ws-duration-seconds", type=float, default=0)
    p_loop.add_argument("--ws-max-messages", type=int, default=None)
    p_loop.add_argument("--max-tokens", type=int, default=25)
    p_loop.add_argument("--enable-reconciliation", action=argparse.BooleanOptionalAction, default=True)
    p_loop.add_argument("--reconciliation-interval-seconds", type=float, default=None)
    p_loop.add_argument("--skip-sleep-for-test", action="store_true")
    p_loop.add_argument("--continue-on-error", action=argparse.BooleanOptionalAction, default=True)
    p_loop.add_argument("--review-csv", default=None)
    p_loop.add_argument("--include-research-candidates", action="store_true")
    p_loop.add_argument("--track-high-confidence", action=argparse.BooleanOptionalAction, default=True)
    p_loop.add_argument("--fallback-executable", action=argparse.BooleanOptionalAction, default=True)

    p_smart_wallet = sub.add_parser("smart-wallet-market")
    p_smart_wallet.add_argument("--condition-id", required=True)
    p_smart_wallet.add_argument("--top-wallets", type=int, default=50)
    p_smart_wallet.add_argument("--sort-by", default="TOTAL_PNL")
    p_smart_wallet.add_argument("--include-trades", action=argparse.BooleanOptionalAction, default=True)
    p_smart_wallet.add_argument("--taker-only", action=argparse.BooleanOptionalAction, default=True)
    p_smart_wallet.add_argument("--output-dir", default="data/reports/smart_wallets")
    p_smart_wallet.add_argument("--max-position-pages", type=int, default=3)
    p_smart_wallet.add_argument("--position-page-size", type=int, default=500)
    p_smart_wallet.add_argument("--trade-page-size", type=int, default=1000)
    p_smart_wallet.add_argument("--max-trades-per-wallet", type=int, default=1000)
    p_smart_wallet.add_argument("--max-trade-pages-per-wallet", type=int, default=1)
    p_smart_wallet.add_argument("--sleep-seconds", type=float, default=0.0)
    p_smart_wallet.add_argument("--allow-large-scan", action="store_true")
    p_smart_wallet.add_argument("--use-cache", action=argparse.BooleanOptionalAction, default=False)
    p_smart_wallet.add_argument("--cache-dir", default="data/cache/smart_wallets")
    p_smart_wallet.add_argument("--with-markouts", action="store_true")
    p_smart_wallet.add_argument("--horizons", default="60,300,900,3600")
    p_smart_wallet.add_argument("--price-source", default="auto")
    p_smart_wallet.add_argument("--max-snapshot-lag-seconds", type=int, default=120)
    p_smart_wallet.add_argument("--wallet-source", choices=("positions", "trades", "auto"), default="auto")
    p_smart_wallet.add_argument("--max-market-trade-pages", type=int, default=3)
    p_smart_wallet.add_argument("--max-market-trades", type=int, default=3000)

    p_smart_wallet_markouts = sub.add_parser("smart-wallet-markouts")
    p_smart_wallet_markouts.add_argument("--input-dir", required=True)
    p_smart_wallet_markouts.add_argument("--condition-id", required=True)
    p_smart_wallet_markouts.add_argument("--price-source", default="auto")
    p_smart_wallet_markouts.add_argument("--horizons", default="60,300,900,3600")
    p_smart_wallet_markouts.add_argument("--max-snapshot-lag-seconds", type=int, default=120)
    p_smart_wallet_markouts.add_argument("--output-dir", default=None)

    p_smart_wallet_systematics = sub.add_parser("smart-wallet-systematics")
    p_smart_wallet_systematics.add_argument("--input-dir", required=True)
    p_smart_wallet_systematics.add_argument("--output-dir", default=None)
    p_smart_wallet_systematics.add_argument("--min-trades", type=int, default=5)

    p_smart_wallet_snapshot = sub.add_parser("smart-wallet-snapshot-diagnose")
    p_smart_wallet_snapshot.add_argument("--input-dir", required=True)
    p_smart_wallet_snapshot.add_argument("--condition-id", default=None)
    p_smart_wallet_snapshot.add_argument("--price-source", default="auto")
    p_smart_wallet_snapshot.add_argument("--output-dir", default=None)

    p_smart_wallet_manifest = sub.add_parser("smart-wallet-build-snapshot-manifest")
    p_smart_wallet_manifest.add_argument("--input-dir", required=True)
    p_smart_wallet_manifest.add_argument("--horizons", default="60,300,900,3600")
    p_smart_wallet_manifest.add_argument("--output-dir", default=None)

    p_smart_wallet_plan = sub.add_parser("smart-wallet-plan-snapshot-collection")
    p_smart_wallet_plan.add_argument("--input-dir", required=True)
    p_smart_wallet_plan.add_argument("--horizons", default="60,300,900,3600")
    p_smart_wallet_plan.add_argument("--output-dir", default=None)

    p_near = sub.add_parser("scan-near-certain")
    p_near.add_argument("--market-limit", type=int, default=3000)
    p_near.add_argument("--orderbook-limit", type=int, default=500)
    p_near.add_argument("--min-price", type=float, default=0.97)
    p_near.add_argument("--max-price", type=float, default=0.995)
    p_near.add_argument("--min-volume", type=float, default=10000.0)
    p_near.add_argument("--max-days-to-expiry", type=float, default=14.0)
    p_near.add_argument("--min-net-return", type=float, default=0.005)
    p_near.add_argument("--dedupe-window-hours", type=float, default=48.0)
    p_near.add_argument("--disable-cache", action="store_true")
    p_near.add_argument("--full-scan", action="store_true")
    p_near.add_argument("--max-pages", type=int, default=None)
    p_near.add_argument("--page-size", type=int, default=100)
    p_near.add_argument("--rate-limit-sleep-ms", type=int, default=0)
    p_near.add_argument("--mock", action="store_true")
    p_near_loop = sub.add_parser("near-certain-loop")
    p_near_loop.add_argument("--iterations", type=int, default=6)
    p_near_loop.add_argument("--interval-seconds", type=float, default=1800.0)
    p_near_loop.add_argument("--market-limit", type=int, default=3000)
    p_near_loop.add_argument("--orderbook-limit", type=int, default=500)
    p_near_loop.add_argument("--min-price", type=float, default=0.97)
    p_near_loop.add_argument("--max-price", type=float, default=0.995)
    p_near_loop.add_argument("--min-volume", type=float, default=10000.0)
    p_near_loop.add_argument("--max-days-to-expiry", type=float, default=14.0)
    p_near_loop.add_argument("--min-net-return", type=float, default=0.005)
    p_near_loop.add_argument("--dedupe-window-hours", type=float, default=48.0)
    p_near_loop.add_argument("--disable-cache", action="store_true")
    p_near_loop.add_argument("--full-scan", action="store_true")
    p_near_loop.add_argument("--max-pages", type=int, default=None)
    p_near_loop.add_argument("--page-size", type=int, default=100)
    p_near_loop.add_argument("--rate-limit-sleep-ms", type=int, default=0)
    p_near_loop.add_argument("--mock", action="store_true")

    p_near_watch = sub.add_parser("near-certain-watch")
    p_near_watch.add_argument("--iterations", type=int, default=12)
    p_near_watch.add_argument("--interval-seconds", type=float, default=300.0)
    p_near_watch.add_argument("--market-limit", type=int, default=3000)
    p_near_watch.add_argument("--orderbook-limit", type=int, default=500)
    p_near_watch.add_argument("--min-price", type=float, default=0.97)
    p_near_watch.add_argument("--max-price", type=float, default=0.995)
    p_near_watch.add_argument("--min-volume", type=float, default=10000.0)
    p_near_watch.add_argument("--max-days-to-expiry", type=float, default=14.0)
    p_near_watch.add_argument("--min-net-return", type=float, default=0.005)
    p_near_watch.add_argument("--run-forever", action="store_true")
    p_near_watch.add_argument("--duration-minutes", type=float, default=None)
    p_near_watch.add_argument("--duration-seconds", type=float, default=None)
    p_near_watch.add_argument("--iterations-explicit-priority", action="store_true")
    p_near_watch.add_argument("--session-name", default="local-watch")
    p_near_watch.add_argument("--refresh-terminal", action=argparse.BooleanOptionalAction, default=False)
    p_near_watch.add_argument("--clear-screen", action=argparse.BooleanOptionalAction, default=False)
    p_near_watch.add_argument("--print-top-n", type=int, default=10)
    p_near_watch.add_argument("--only-new", action="store_true")
    p_near_watch.add_argument("--disable-cache", action="store_true")
    p_near_watch.add_argument("--cache-window-hours", type=float, default=48.0)
    p_near_watch.add_argument("--save-rejected", action="store_true")
    p_near_watch.add_argument("--show-rejections", action=argparse.BooleanOptionalAction, default=True)
    p_near_watch.add_argument("--show-deltas", action=argparse.BooleanOptionalAction, default=True)
    p_near_watch.add_argument("--show-health", action=argparse.BooleanOptionalAction, default=True)
    p_near_watch.add_argument("--show-final-table", action=argparse.BooleanOptionalAction, default=True)
    p_near_watch.add_argument("--export-session-summary", action=argparse.BooleanOptionalAction, default=True)
    p_near_watch.add_argument("--status-every-seconds", type=float, default=0.0)
    p_near_watch.add_argument("--compact", action="store_true")
    p_near_watch.add_argument("--verbose", action="store_true")
    p_near_watch.add_argument("--sleep-jitter-seconds", type=float, default=0.0)
    p_near_watch.add_argument("--continue-on-error", action=argparse.BooleanOptionalAction, default=True)
    p_near_watch.add_argument("--full-scan", action="store_true")
    p_near_watch.add_argument("--max-pages", type=int, default=None)
    p_near_watch.add_argument("--page-size", type=int, default=100)
    p_near_watch.add_argument("--rate-limit-sleep-ms", type=int, default=0)
    p_near_watch.add_argument("--rejected-examples-per-reason", type=int, default=10)
    p_near_watch.add_argument("--show-alpha-families", action="store_true")
    p_near_watch.add_argument("--show-sensitivity-summary", action="store_true")
    p_near_watch.add_argument("--mock", action="store_true")
    p_football_odds_coverage = sub.add_parser("football-odds-coverage")
    p_football_odds_coverage.add_argument("--odds-csv", default="data/processed/external_odds/the_odds_api_football_odds_latest.csv")
    p_diagnostics = sub.add_parser("diagnose-football-provider-matching")
    p_diagnostics.add_argument("--manual-odds-csv", default=None)
    p_diagnostics.add_argument("--provider-odds-csv", default="data/processed/external_odds/the_odds_api_football_odds_latest.csv")
    p_diagnostics.add_argument("--pm-markets", default="latest")
    p_diagnostics.add_argument("--pm-orderbooks", default="latest")
    p_diagnostics.add_argument("--fair-value-csv", default=None)
    p_diagnostics.add_argument("--output-dir", default="data/reports/football_only")
    p_diagnostics.add_argument("--max-time-diff-minutes", type=int, default=180)
    p_diagnostics.add_argument("--alias-suggestions", action=argparse.BooleanOptionalAction, default=True)
    p_diagnostics.add_argument("--include-row-level", action=argparse.BooleanOptionalAction, default=True)
    p_provider_dry_run = sub.add_parser("football-provider-dry-run")
    p_provider_dry_run.add_argument("--provider", default="the_odds_api")
    p_provider_dry_run.add_argument("--sport-key", default="soccer_epl")
    p_provider_dry_run.add_argument("--regions", default="uk,eu")
    p_provider_dry_run.add_argument("--markets", default="h2h,totals")
    p_provider_dry_run.add_argument("--odds-format", default="decimal")
    p_provider_dry_run.add_argument("--bookmakers", default=None)
    p_provider_dry_run.add_argument("--bookmaker-priority", default=None)
    p_provider_dry_run.add_argument("--max-bookmakers-per-event", type=int, default=None)
    p_provider_dry_run.add_argument("--bookmaker-selection-mode", default=None)
    p_provider_dry_run.add_argument("--mock", action="store_true")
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
    p_football_fair.add_argument("--review-csv", default=None)
    p_prepare_review = sub.add_parser("prepare-football-paper-review")
    p_prepare_review.add_argument("--fair-value-csv", default="data/processed/external_fair_value/external_fair_value_football_latest.csv")
    p_prepare_review.add_argument("--output", default="data/manual_odds/football_candidate_review_approved_v1.csv")
    p_candidate_log = sub.add_parser("football-candidate-log")
    p_candidate_log.add_argument("--ready-csv", default="data/reports/football_only/football_ready_for_paper_latest.csv")
    p_candidate_log.add_argument("--odds-csv", default=None)
    p_candidate_log.add_argument("--review-csv", default=None)
    p_candidate_log.add_argument("--iterations", type=int, default=1)
    p_candidate_log.add_argument("--interval-seconds", type=float, default=0.0)
    p_audit_football = sub.add_parser("audit-football-candidates")
    p_audit_football.add_argument("--fair-value-csv", default="data/processed/external_fair_value/external_fair_value_football_latest.csv")
    p_ws = sub.add_parser("polymarket-ws-stream")
    p_ws.add_argument("--selection-mode", default="top_quality_football")
    p_ws.add_argument("--token-id", action="append", default=[])
    p_ws.add_argument("--max-tokens", type=int, default=20)
    p_ws.add_argument("--duration-seconds", type=float, default=None)
    p_ws.add_argument("--max-messages", type=int, default=None)
    p_ws.add_argument("--mock", action="store_true")
    p_ws.add_argument("--enable-reconciliation", dest="enable_reconciliation", action="store_true", default=None)
    p_ws.add_argument("--disable-reconciliation", dest="enable_reconciliation", action="store_false")
    p_ws.add_argument("--reconciliation-interval-seconds", type=float, default=None)
    p_ws.add_argument("--candidate-lifecycle", action="store_true")
    p_ws.add_argument("--fair-value-csv", default=None)
    p_ws.add_argument("--ready-csv", default=None)
    p_ws.add_argument("--include-research-candidates", action="store_true")
    p_ws.add_argument("--min-edge-net", type=float, default=None)
    p_ws.add_argument("--max-spread", type=float, default=None)
    p_provider_lifecycle = sub.add_parser("provider-real-lifecycle")
    p_provider_lifecycle.add_argument("--provider", default="the_odds_api")
    p_provider_lifecycle.add_argument("--mock-provider", action="store_true")
    p_provider_lifecycle.add_argument("--sport-key", default="soccer_epl")
    p_provider_lifecycle.add_argument("--regions", default="uk,eu")
    p_provider_lifecycle.add_argument("--markets", default="h2h,totals")
    p_provider_lifecycle.add_argument("--odds-format", default="decimal")
    p_provider_lifecycle.add_argument("--bookmaker-selection-mode", default="priority")
    p_provider_lifecycle.add_argument("--market-limit", type=int, default=500)
    p_provider_lifecycle.add_argument("--orderbook-limit", type=int, default=200)
    p_provider_lifecycle.add_argument("--ws-duration-seconds", type=float, default=60.0)
    p_provider_lifecycle.add_argument("--ws-max-messages", type=int, default=None)
    p_provider_lifecycle.add_argument("--max-tokens", type=int, default=10)
    p_provider_lifecycle.add_argument("--enable-reconciliation", dest="enable_reconciliation", action="store_true", default=True)
    p_provider_lifecycle.add_argument("--disable-reconciliation", dest="enable_reconciliation", action="store_false")
    p_provider_lifecycle.add_argument("--reconciliation-interval-seconds", type=float, default=None)
    p_provider_lifecycle.add_argument("--review-csv", default=None)
    p_provider_lifecycle.add_argument("--include-research-candidates", action="store_true")
    p_provider_lifecycle.add_argument("--track-high-confidence", action="store_true")
    p_provider_lifecycle.add_argument("--fallback-executable", action=argparse.BooleanOptionalAction, default=True)
    p_provider_lifecycle.add_argument("--min-edge-net", type=float, default=None)
    p_provider_lifecycle.add_argument("--max-spread", type=float, default=None)
    p_provider_lifecycle.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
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
        "collect-football-odds": lambda: collect_football_odds(provider=args.provider, sport_key=args.sport_key, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmakers=args.bookmakers, bookmaker_priority=args.bookmaker_priority, max_bookmakers_per_event=args.max_bookmakers_per_event, bookmaker_selection_mode=args.bookmaker_selection_mode, mock=args.mock),
        "list-odds-sports": lambda: list_odds_sports(provider=args.provider, filter=args.filter, mock=args.mock),
        "collect-football-odds-multi": lambda: collect_football_odds_multi_cli(provider=args.provider, sport_keys=args.sport_keys, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmaker_selection_mode=args.bookmaker_selection_mode, mock=args.mock),
        "list-esports-odds-sports": lambda: list_esports_odds_sports(provider=args.provider, mock=args.mock),
        "collect-esports-markets": lambda: collect_esports_markets(market_limit=args.market_limit, event_limit=args.event_limit, orderbook_limit=args.orderbook_limit, include_sports_metadata=args.include_sports_metadata, include_tags=args.include_tags, include_slug_seeds=args.include_slug_seeds),
        "collect-esports-odds": lambda: collect_esports_odds_cli(provider=args.provider, sport_keys=args.sport_keys, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmaker_selection_mode=args.bookmaker_selection_mode, mock=args.mock),
        "esports-provider-options": esports_provider_options,
        "esports-provider-decision": lambda: esports_provider_decision(provider=args.provider, market_limit=args.market_limit, event_limit=args.event_limit, orderbook_limit=args.orderbook_limit, mock=args.mock),
        "esports-odds-template": lambda: esports_odds_template(market_limit=args.market_limit, event_limit=args.event_limit, orderbook_limit=args.orderbook_limit, output=args.output),
        "esports-provider-evaluate": lambda: esports_provider_evaluate_cli(providers=args.providers, games=args.games, markets=args.markets, mock_if_no_key=args.mock_if_no_key),
        "collect-esports-odds-auto": lambda: collect_esports_odds_auto_cli(provider=args.provider, games=args.games, markets=args.markets, mock_if_no_key=args.mock_if_no_key),
        "esports-provider-overlap": lambda: esports_provider_overlap_cli(provider_odds_csv=args.provider_odds_csv, pm_esports_csv=args.pm_esports_csv, allow_mock_fair_value_for_tests=args.allow_mock_fair_value_for_tests),
        "esports-provider-lifecycle": lambda: esports_provider_lifecycle(provider=args.provider, sport_keys=args.sport_keys, games=args.games, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmaker_selection_mode=args.bookmaker_selection_mode, market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, ws_duration_seconds=args.ws_duration_seconds, mock=args.mock, mock_if_no_key=args.mock_if_no_key),
        "provider-real-lifecycle-multi": lambda: provider_real_lifecycle_multi(provider=args.provider, mock_provider=args.mock_provider, sport_keys=args.sport_keys, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmaker_selection_mode=args.bookmaker_selection_mode, market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, ws_duration_seconds=args.ws_duration_seconds, ws_max_messages=args.ws_max_messages, max_tokens=args.max_tokens, enable_reconciliation=args.enable_reconciliation, reconciliation_interval_seconds=args.reconciliation_interval_seconds, review_csv=args.review_csv, include_research_candidates=args.include_research_candidates, track_high_confidence=args.track_high_confidence, fallback_executable=args.fallback_executable, min_edge_net=args.min_edge_net, max_spread=args.max_spread, dry_run=args.dry_run),
        "multi-league-research-loop": lambda: multi_league_research_loop(provider=args.provider, mock_provider=args.mock_provider, sport_keys=args.sport_keys, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmaker_selection_mode=args.bookmaker_selection_mode, market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, iterations=args.iterations, interval_seconds=args.interval_seconds, ws_duration_seconds=args.ws_duration_seconds, ws_max_messages=args.ws_max_messages, max_tokens=args.max_tokens, enable_reconciliation=args.enable_reconciliation, reconciliation_interval_seconds=args.reconciliation_interval_seconds, skip_sleep_for_test=args.skip_sleep_for_test, continue_on_error=args.continue_on_error, review_csv=args.review_csv, include_research_candidates=args.include_research_candidates, track_high_confidence=args.track_high_confidence, fallback_executable=args.fallback_executable),
        "smart-wallet-market": lambda: smart_wallet_market(condition_id=args.condition_id, top_wallets=args.top_wallets, sort_by=args.sort_by, include_trades=args.include_trades, taker_only=args.taker_only, output_dir=args.output_dir, max_position_pages=args.max_position_pages, position_page_size=args.position_page_size, trade_page_size=args.trade_page_size, max_trades_per_wallet=args.max_trades_per_wallet, max_trade_pages_per_wallet=args.max_trade_pages_per_wallet, sleep_seconds=args.sleep_seconds, allow_large_scan=args.allow_large_scan, use_cache=args.use_cache, cache_dir=args.cache_dir, with_markouts=args.with_markouts, horizons=args.horizons, price_source=args.price_source, max_snapshot_lag_seconds=args.max_snapshot_lag_seconds, wallet_source=args.wallet_source, max_market_trade_pages=args.max_market_trade_pages, max_market_trades=args.max_market_trades),
        "smart-wallet-markouts": lambda: smart_wallet_markouts(input_dir=args.input_dir, condition_id=args.condition_id, price_source=args.price_source, horizons=args.horizons, max_snapshot_lag_seconds=args.max_snapshot_lag_seconds, output_dir=args.output_dir),
        "smart-wallet-systematics": lambda: smart_wallet_systematics(input_dir=args.input_dir, output_dir=args.output_dir, min_trades=args.min_trades),
        "smart-wallet-snapshot-diagnose": lambda: smart_wallet_snapshot_diagnose(input_dir=args.input_dir, condition_id=args.condition_id, price_source=args.price_source, output_dir=args.output_dir),
        "smart-wallet-build-snapshot-manifest": lambda: smart_wallet_build_snapshot_manifest(input_dir=args.input_dir, horizons=args.horizons, output_dir=args.output_dir),
        "smart-wallet-plan-snapshot-collection": lambda: smart_wallet_plan_snapshot_collection(input_dir=args.input_dir, horizons=args.horizons, output_dir=args.output_dir),
        "scan-near-certain": lambda: scan_near_certain(market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, min_price=args.min_price, max_price=args.max_price, min_volume=args.min_volume, max_days_to_expiry=args.max_days_to_expiry, min_net_return=args.min_net_return, disable_cache=args.disable_cache, dedupe_window_hours=args.dedupe_window_hours, full_scan=args.full_scan, max_pages=args.max_pages, page_size=args.page_size, rate_limit_sleep_ms=args.rate_limit_sleep_ms, mock=args.mock),
        "near-certain-loop": lambda: near_certain_loop(iterations=args.iterations, interval_seconds=args.interval_seconds, market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, min_price=args.min_price, max_price=args.max_price, min_volume=args.min_volume, max_days_to_expiry=args.max_days_to_expiry, min_net_return=args.min_net_return, disable_cache=args.disable_cache, dedupe_window_hours=args.dedupe_window_hours, full_scan=args.full_scan, max_pages=args.max_pages, page_size=args.page_size, rate_limit_sleep_ms=args.rate_limit_sleep_ms, mock=args.mock),
        "near-certain-watch": lambda: near_certain_watch(iterations=args.iterations, interval_seconds=args.interval_seconds, market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, min_price=args.min_price, max_price=args.max_price, min_volume=args.min_volume, max_days_to_expiry=args.max_days_to_expiry, min_net_return=args.min_net_return, run_forever=args.run_forever, duration_minutes=args.duration_minutes, duration_seconds=args.duration_seconds, iterations_explicit_priority=args.iterations_explicit_priority, session_name=args.session_name, refresh_terminal=args.refresh_terminal, clear_screen=args.clear_screen, print_top_n=args.print_top_n, only_new=args.only_new, disable_cache=args.disable_cache, cache_window_hours=args.cache_window_hours, save_rejected=args.save_rejected, show_rejections=args.show_rejections, show_deltas=args.show_deltas, show_health=args.show_health, show_final_table=args.show_final_table, export_session_summary=args.export_session_summary, status_every_seconds=args.status_every_seconds, compact=args.compact, verbose=args.verbose, sleep_jitter_seconds=args.sleep_jitter_seconds, continue_on_error=args.continue_on_error, full_scan=args.full_scan, max_pages=args.max_pages, page_size=args.page_size, rate_limit_sleep_ms=args.rate_limit_sleep_ms, rejected_examples_per_reason=args.rejected_examples_per_reason, show_alpha_families=args.show_alpha_families, show_sensitivity_summary=args.show_sensitivity_summary, mock=args.mock),
        "football-odds-coverage": lambda: football_odds_coverage(args.odds_csv),
        "diagnose-football-provider-matching": lambda: diagnose_football_provider_matching(manual_odds_csv=args.manual_odds_csv, provider_odds_csv=args.provider_odds_csv, pm_markets=args.pm_markets, pm_orderbooks=args.pm_orderbooks, fair_value_csv=args.fair_value_csv, output_dir=args.output_dir, max_time_diff_minutes=args.max_time_diff_minutes, alias_suggestions=args.alias_suggestions, include_row_level=args.include_row_level),
        "football-provider-dry-run": lambda: football_provider_dry_run(provider=args.provider, sport_key=args.sport_key, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmakers=args.bookmakers, bookmaker_priority=args.bookmaker_priority, max_bookmakers_per_event=args.max_bookmakers_per_event, bookmaker_selection_mode=args.bookmaker_selection_mode, mock=args.mock),
        "football-odds-template": lambda: football_odds_template(market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, output=args.output),
        "validate-football-odds-csv": lambda: validate_football_odds_csv_cli(args.odds_csv),
        "match-odds": lambda: match_odds(args.odds_csv, markets_path=args.markets_path, orderbooks_path=args.orderbooks_path, universe_profile=args.universe_profile),
        "external-fair-value-report": lambda: external_fair_value_report(args.odds_csv, markets_path=args.markets_path, orderbooks_path=args.orderbooks_path, universe_profile=args.universe_profile),
        "football-fair-value": lambda: football_fair_value(args.odds_csv, review_csv=args.review_csv),
        "prepare-football-paper-review": lambda: prepare_football_paper_review(args.fair_value_csv, output=args.output),
        "football-candidate-log": lambda: football_candidate_log(args.ready_csv, odds_csv=args.odds_csv, review_csv=args.review_csv, iterations=args.iterations, interval_seconds=args.interval_seconds),
        "audit-football-candidates": lambda: audit_football_candidates_cli(args.fair_value_csv),
        "polymarket-ws-stream": lambda: polymarket_ws_stream(selection_mode=args.selection_mode, token_id=args.token_id, max_tokens=args.max_tokens, duration_seconds=args.duration_seconds, max_messages=args.max_messages, mock=args.mock, enable_reconciliation=args.enable_reconciliation, reconciliation_interval_seconds=args.reconciliation_interval_seconds, candidate_lifecycle=args.candidate_lifecycle, fair_value_csv=args.fair_value_csv, ready_csv=args.ready_csv, include_research_candidates=args.include_research_candidates, min_edge_net=args.min_edge_net, max_spread=args.max_spread),
        "provider-real-lifecycle": lambda: provider_real_lifecycle(provider=args.provider, mock_provider=args.mock_provider, sport_key=args.sport_key, regions=args.regions, markets=args.markets, odds_format=args.odds_format, bookmaker_selection_mode=args.bookmaker_selection_mode, market_limit=args.market_limit, orderbook_limit=args.orderbook_limit, ws_duration_seconds=args.ws_duration_seconds, ws_max_messages=args.ws_max_messages, max_tokens=args.max_tokens, enable_reconciliation=args.enable_reconciliation, reconciliation_interval_seconds=args.reconciliation_interval_seconds, review_csv=args.review_csv, include_research_candidates=args.include_research_candidates, track_high_confidence=args.track_high_confidence, fallback_executable=args.fallback_executable, min_edge_net=args.min_edge_net, max_spread=args.max_spread, dry_run=args.dry_run),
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
