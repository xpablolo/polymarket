"""Skeleton tournament simulation primitives."""

from __future__ import annotations

from random import Random


def simulate_knockout_round(matchups: list[tuple[str, str, float]], *, seed: int | None = None) -> list[str]:
    """Return winners for matchups with home/team-a win probabilities."""
    rng = Random(seed)
    winners: list[str] = []
    for team_a, team_b, prob_a in matchups:
        if not 0 <= prob_a <= 1:
            raise ValueError("prob_a must be in [0, 1]")
        winners.append(team_a if rng.random() < prob_a else team_b)
    return winners
