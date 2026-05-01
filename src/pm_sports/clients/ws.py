"""WebSocket subscription payload helpers and mock stream.

The real market channel is public, but this project defaults to mock-safe flows.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from pm_sports.schemas import OrderBookSnapshot


class CLOBMarketWS:
    def __init__(self, url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market") -> None:
        self.url = url

    @staticmethod
    def subscription_payload(asset_ids: list[str], *, custom_feature_enabled: bool = True) -> dict[str, object]:
        return {"type": "market", "assets_ids": asset_ids, "custom_feature_enabled": custom_feature_enabled}

    def stream(self, asset_ids: list[str]) -> Iterator[dict[str, object]]:
        raise NotImplementedError("Real WebSocket streaming is intentionally not enabled in the safe scaffold.")


class MockMarketWS:
    def __init__(self, snapshots: Iterable[OrderBookSnapshot]) -> None:
        self.snapshots = list(snapshots)

    def stream(self) -> Iterator[OrderBookSnapshot]:
        yield from self.snapshots
