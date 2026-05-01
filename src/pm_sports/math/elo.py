"""Elo rating helpers."""

from __future__ import annotations


def expected_score(rating_a: float, rating_b: float, scale: float = 400.0) -> float:
    return 1.0 / (1.0 + 10.0 ** ((rating_b - rating_a) / scale))


def update_elo(rating: float, expected: float, actual: float, k: float = 20.0) -> float:
    if not 0 <= expected <= 1 or not 0 <= actual <= 1:
        raise ValueError("expected and actual must be probabilities")
    return rating + k * (actual - expected)


def margin_multiplier(goal_diff: int) -> float:
    return 1.0 + max(0, abs(goal_diff) - 1) * 0.15
