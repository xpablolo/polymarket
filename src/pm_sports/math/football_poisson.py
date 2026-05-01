"""Small football/soccer Poisson model helpers for research baselines."""

from __future__ import annotations

import math


def poisson_pmf(lam: float, goals: int) -> float:
    if lam < 0 or goals < 0:
        raise ValueError("lambda and goals must be non-negative")
    return math.exp(-lam) * (lam**goals) / math.factorial(goals)


def score_matrix(home_xg: float, away_xg: float, max_goals: int = 10) -> list[list[float]]:
    return [
        [poisson_pmf(home_xg, h) * poisson_pmf(away_xg, a) for a in range(max_goals + 1)]
        for h in range(max_goals + 1)
    ]


def match_outcome_probabilities(home_xg: float, away_xg: float, max_goals: int = 10) -> dict[str, float]:
    matrix = score_matrix(home_xg, away_xg, max_goals=max_goals)
    home = draw = away = 0.0
    for h, row in enumerate(matrix):
        for a, probability in enumerate(row):
            if h > a:
                home += probability
            elif h == a:
                draw += probability
            else:
                away += probability
    total = home + draw + away
    # Matrix truncation loses a tiny tail. Normalize for downstream strategy usage.
    return {"home": home / total, "draw": draw / total, "away": away / total}
