"""Calibration table helpers."""

from __future__ import annotations


def bucket_probability(probability: float, *, width: float = 0.05) -> tuple[float, float]:
    if not 0 <= probability <= 1:
        raise ValueError("probability must be in [0, 1]")
    if width <= 0:
        raise ValueError("width must be positive")
    lower = min(1.0, max(0.0, int(probability / width) * width))
    upper = min(1.0, lower + width)
    return (round(lower, 10), round(upper, 10))


__all__ = ["bucket_probability"]
