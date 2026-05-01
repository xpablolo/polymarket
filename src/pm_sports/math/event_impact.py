"""Event-impact skeletons for future injury/news/red-card models."""

from __future__ import annotations


def apply_probability_delta(base_probability: float, delta: float) -> float:
    """Apply and clamp an event-driven probability delta."""
    return min(max(base_probability + delta, 0.0), 1.0)
