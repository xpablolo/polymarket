"""Replay helpers."""

from __future__ import annotations

from collections.abc import Iterable

from pm_sports.schemas import OrderBookSnapshot


def batch_by_timestamp(snapshots: Iterable[OrderBookSnapshot]) -> list[list[OrderBookSnapshot]]:
    grouped: dict[str, list[OrderBookSnapshot]] = {}
    for snapshot in snapshots:
        grouped.setdefault(snapshot.timestamp.isoformat(), []).append(snapshot)
    return [grouped[key] for key in sorted(grouped)]
