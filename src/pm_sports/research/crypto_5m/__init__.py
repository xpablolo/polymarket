"""BTC 5-minute Up/Down Polymarket research observer package.

This package is research-only and uses public/no-auth data endpoints only.
It has no wallet, private-key, auth, order-placement, broker, real trading,
or backtesting functionality. Any paper logic is simulated diagnostics only.
"""

from pm_sports.research.crypto_5m.discovery import discover_btc_5m_window, deterministic_btc_5m_slug
from pm_sports.research.crypto_5m.overreaction import detect_early_overreaction
from pm_sports.research.crypto_5m.price_to_beat import PriceToBeatTracker

__all__ = [
    "PriceToBeatTracker",
    "detect_early_overreaction",
    "deterministic_btc_5m_slug",
    "discover_btc_5m_window",
]
