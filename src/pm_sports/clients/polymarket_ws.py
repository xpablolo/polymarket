"""Compatibility wrapper for the public CLOB market websocket helper."""

from __future__ import annotations

from pm_sports.clients.ws import CLOBMarketWS, MockMarketWS

PolymarketMarketWS = CLOBMarketWS

__all__ = ["CLOBMarketWS", "MockMarketWS", "PolymarketMarketWS"]
