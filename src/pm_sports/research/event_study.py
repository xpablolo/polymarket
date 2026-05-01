"""Event-study placeholders for sports news/injury/kickoff research."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class EventWindow:
    event_time: datetime
    minutes_before: int = 60
    minutes_after: int = 60


__all__ = ["EventWindow"]
