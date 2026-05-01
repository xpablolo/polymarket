"""P&L helpers."""

from __future__ import annotations

from pm_sports.schemas import Position


def mark_to_market(cash: float, positions: dict[str, Position], marks: dict[str, float]) -> float:
    return cash + sum(position.quantity * marks.get(token_id, position.avg_price) for token_id, position in positions.items())
