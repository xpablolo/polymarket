"""Research-only smart-wallet data collection and profiling utilities."""

from pm_sports.research.smart_wallets.client import SmartWalletDataClient, SmartWalletDataError
from pm_sports.research.smart_wallets.collector import SmartWalletMarketDataset, collect_market_smart_wallets
from pm_sports.research.smart_wallets.diagnostics import diagnose_snapshot_coverage, write_snapshot_coverage_diagnostics
from pm_sports.research.smart_wallets.markouts import compute_trade_markouts, run_smart_wallet_markout_analysis, summarize_wallet_markouts
from pm_sports.research.smart_wallets.snapshot_manifest import build_required_snapshot_manifest, write_snapshot_collection_plan, write_snapshot_manifest_bundle
from pm_sports.research.smart_wallets.profiles import build_wallet_profiles
from pm_sports.research.smart_wallets.reports import write_smart_wallet_markout_report, write_smart_wallet_report
from pm_sports.research.smart_wallets.schemas import MarketPosition, PriceSnapshot, TradeMarkout, WalletMarkoutSummary, WalletProfile, WalletTrade
from pm_sports.research.smart_wallets.systematics import build_systematic_wallet_features, write_systematic_wallet_report

__all__ = [
    "MarketPosition",
    "PriceSnapshot",
    "SmartWalletDataClient",
    "SmartWalletDataError",
    "SmartWalletMarketDataset",
    "TradeMarkout",
    "WalletMarkoutSummary",
    "WalletProfile",
    "WalletTrade",
    "build_required_snapshot_manifest",
    "build_systematic_wallet_features",
    "build_wallet_profiles",
    "collect_market_smart_wallets",
    "compute_trade_markouts",
    "diagnose_snapshot_coverage",
    "run_smart_wallet_markout_analysis",
    "summarize_wallet_markouts",
    "write_snapshot_collection_plan",
    "write_snapshot_coverage_diagnostics",
    "write_snapshot_manifest_bundle",
    "write_smart_wallet_markout_report",
    "write_smart_wallet_report",
    "write_systematic_wallet_report",
]
