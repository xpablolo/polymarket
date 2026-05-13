"""Behavioral profile construction for public smart-wallet research datasets."""

from __future__ import annotations

from collections import defaultdict

from pm_sports.research.smart_wallets.schemas import MarketPosition, WalletProfile, WalletTrade

LOW_SAMPLE = "LOW_SAMPLE"
NO_TRADES_FOUND = "NO_TRADES_FOUND"
CONCENTRATED_POSITION = "CONCENTRATED_POSITION"
UNREALIZED_DOMINATED = "UNREALIZED_DOMINATED"


def build_wallet_profiles(positions: list[MarketPosition], trades: list[WalletTrade]) -> list[WalletProfile]:
    """Aggregate public positions/trades into neutral wallet behavioral profiles."""
    position_groups: dict[tuple[str, str], list[MarketPosition]] = defaultdict(list)
    trade_groups: dict[tuple[str, str], list[WalletTrade]] = defaultdict(list)

    for position in positions:
        if not position.proxy_wallet:
            continue
        position_groups[(position.proxy_wallet, position.condition_id)].append(position)
    for trade in trades:
        if not trade.proxy_wallet:
            continue
        trade_groups[(trade.proxy_wallet, trade.condition_id)].append(trade)

    keys = sorted(set(position_groups) | set(trade_groups))
    profiles = [_profile_for_group(proxy_wallet, condition_id, position_groups.get((proxy_wallet, condition_id), []), trade_groups.get((proxy_wallet, condition_id), [])) for proxy_wallet, condition_id in keys]
    return sorted(profiles, key=lambda item: item.total_pnl, reverse=True)


def _profile_for_group(proxy_wallet: str, condition_id: str, positions: list[MarketPosition], trades: list[WalletTrade]) -> WalletProfile:
    n_trades = len(trades)
    buy_trades = sum(1 for trade in trades if trade.side.upper() == "BUY")
    sell_trades = sum(1 for trade in trades if trade.side.upper() == "SELL")
    total_buy_size = sum(trade.size for trade in trades if trade.side.upper() == "BUY")
    total_sell_size = sum(trade.size for trade in trades if trade.side.upper() == "SELL")
    gross_volume = sum(trade.size * trade.price for trade in trades)
    total_trade_size = sum(trade.size for trade in trades)
    buy_notional = sum(trade.size * trade.price for trade in trades if trade.side.upper() == "BUY")
    sell_notional = sum(trade.size * trade.price for trade in trades if trade.side.upper() == "SELL")
    timestamps = sorted(trade.timestamp for trade in trades if trade.timestamp)

    realized_pnl = sum(position.realized_pnl for position in positions)
    total_pnl = sum(position.total_pnl for position in positions)
    cash_pnl = sum(position.cash_pnl for position in positions)
    current_size = sum(position.size for position in positions)
    current_value = sum(position.current_value for position in positions)
    dominant_position = max(positions, key=lambda item: abs(item.current_value) or abs(item.size), default=None)

    sample_warnings: list[str] = []
    concentration_warnings: list[str] = []
    if positions and not trades:
        sample_warnings.append(NO_TRADES_FOUND)
    if n_trades < 3:
        sample_warnings.append(LOW_SAMPLE)
    if _is_concentrated(positions, gross_volume=gross_volume, total_trade_size=total_trade_size):
        concentration_warnings.append(CONCENTRATED_POSITION)
    if _is_unrealized_dominated(total_pnl=total_pnl, realized_pnl=realized_pnl, cash_pnl=cash_pnl, current_value=current_value):
        concentration_warnings.append(UNREALIZED_DOMINATED)

    return WalletProfile(
        proxy_wallet=proxy_wallet,
        condition_id=condition_id,
        n_trades=n_trades,
        buy_trades=buy_trades,
        sell_trades=sell_trades,
        total_buy_size=total_buy_size,
        total_sell_size=total_sell_size,
        gross_volume=gross_volume,
        avg_trade_size=(total_trade_size / n_trades) if n_trades else 0.0,
        vwap_buy=(buy_notional / total_buy_size) if total_buy_size else None,
        vwap_sell=(sell_notional / total_sell_size) if total_sell_size else None,
        first_trade_ts=timestamps[0] if timestamps else "",
        last_trade_ts=timestamps[-1] if timestamps else "",
        realized_pnl=realized_pnl,
        total_pnl=total_pnl,
        cash_pnl=cash_pnl,
        current_size=current_size,
        current_value=current_value,
        outcome=dominant_position.outcome if dominant_position else (trades[0].outcome if trades else ""),
        concentration_warning=";".join(dict.fromkeys(concentration_warnings)),
        sample_warning=";".join(dict.fromkeys(sample_warnings)),
    )


def _is_concentrated(positions: list[MarketPosition], *, gross_volume: float, total_trade_size: float) -> bool:
    if not positions:
        return False
    abs_values = [abs(position.current_value) for position in positions]
    total_abs_value = sum(abs_values)
    if len(positions) > 1 and total_abs_value > 0 and max(abs_values) / total_abs_value >= 0.85:
        return True
    if gross_volume > 0 and total_abs_value > gross_volume * 1.25:
        return True
    abs_size = sum(abs(position.size) for position in positions)
    return bool(total_trade_size > 0 and abs_size > total_trade_size * 1.25)


def _is_unrealized_dominated(*, total_pnl: float, realized_pnl: float, cash_pnl: float, current_value: float) -> bool:
    if abs(total_pnl) < 1e-9:
        return False
    realized_share = abs(realized_pnl) / abs(total_pnl)
    non_realized_component = max(abs(total_pnl - realized_pnl), abs(cash_pnl), abs(current_value))
    return realized_share < 0.25 and non_realized_component >= abs(total_pnl) * 0.5
