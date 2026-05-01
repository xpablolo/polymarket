"""Mock clients for tests, smoke runs, and notebooks."""

from __future__ import annotations

from pm_sports.clients.odds import MockOddsClient
from pm_sports.clients.ws import MockMarketWS

__all__ = ["MockOddsClient", "MockMarketWS"]
