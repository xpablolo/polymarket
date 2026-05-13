from __future__ import annotations

from pm_sports.research.smart_wallets.universe.strategy_inference import (
    BURST_TRADER,
    DIRECTIONAL_HOLDER,
    LOW_SAMPLE,
    MARKET_MAKER_LIKE,
    SYSTEMATIC_TAKER_CANDIDATE,
    infer_wallet_strategy,
)


def test_infer_market_maker_like_balanced_recurring_flow():
    result = infer_wallet_strategy(
        {
            "total_trades": 80,
            "n_markets_seen": 3,
            "total_gross_volume": 8_000,
            "buy_trades": 42,
            "sell_trades": 38,
            "dominant_side_ratio": 0.525,
            "repeated_size_ratio": 0.55,
            "interarrival_cv": 0.30,
            "median_interarrival_seconds": 120,
            "price_band_width": 0.08,
            "unique_price_levels": 12,
            "dominant_market_trade_ratio": 0.45,
            "market_concentration_hhi": 0.35,
        }
    )

    assert result["classification"] == MARKET_MAKER_LIKE
    assert "not proof" in result["reason_long"]
    assert result["confidence"] in {"medium", "high"}


def test_infer_systematic_taker_candidate_from_repeated_size_multi_market():
    result = infer_wallet_strategy(
        {
            "total_trades": 35,
            "n_markets_seen": 4,
            "total_gross_volume": 2_500,
            "buy_trades": 25,
            "sell_trades": 10,
            "dominant_side_ratio": 0.71,
            "repeated_size_ratio": 0.62,
            "interarrival_cv": 0.70,
            "median_interarrival_seconds": 300,
            "price_band_width": 0.20,
            "dominant_market_trade_ratio": 0.40,
            "market_concentration_hhi": 0.30,
        }
    )

    assert result["classification"] == SYSTEMATIC_TAKER_CANDIDATE
    assert "descriptive" in result["reason_long"]


def test_infer_burst_trader_from_short_high_cadence_window():
    result = infer_wallet_strategy(
        {
            "total_trades": 15,
            "n_markets_seen": 1,
            "buy_trades": 9,
            "sell_trades": 6,
            "dominant_side_ratio": 0.60,
            "repeated_size_ratio": 0.20,
            "active_duration_seconds": 1_200,
            "trades_per_hour": 45,
            "median_interarrival_seconds": 50,
            "interarrival_cv": 1.2,
            "price_band_width": 0.20,
        }
    )

    assert result["classification"] == BURST_TRADER
    assert result["confidence"] in {"low", "medium"}


def test_infer_directional_holder_from_one_sided_long_window():
    result = infer_wallet_strategy(
        {
            "total_trades": 12,
            "n_markets_seen": 1,
            "buy_trades": 12,
            "sell_trades": 0,
            "dominant_side_ratio": 1.0,
            "buy_sell_balance": 1.0,
            "active_duration_seconds": 48 * 3600,
            "trades_per_hour": 0.25,
            "unique_price_levels": 3,
            "price_band_width": 0.10,
        }
    )

    assert result["classification"] == DIRECTIONAL_HOLDER
    assert "wallet-level" in result["reason_long"]


def test_infer_low_sample_has_high_confidence_low_sample_label():
    result = infer_wallet_strategy({"total_trades": 2, "n_markets_seen": 1})

    assert result["classification"] == LOW_SAMPLE
    assert result["confidence"] in {"medium", "high"}
