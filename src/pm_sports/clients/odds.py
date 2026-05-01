"""External odds adapters: CSV and deterministic mocks only."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable

from pm_sports.schemas import ExternalOddsSnapshot


class OddsCSVClient:
    """Read odds from CSV rows: event_id,bookmaker,sport,market,selection,odds,odds_format."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def snapshots(self) -> list[ExternalOddsSnapshot]:
        grouped: dict[tuple[str, str, str, str, str], dict[str, float]] = {}
        with self.path.open(newline="") as handle:
            for row in csv.DictReader(handle):
                key = (
                    row["event_id"],
                    row["bookmaker"],
                    row["sport"],
                    row["market"],
                    row.get("odds_format", "decimal"),
                )
                grouped.setdefault(key, {})[row["selection"]] = float(row["odds"])
        return [
            ExternalOddsSnapshot(
                event_id=event_id,
                bookmaker=bookmaker,
                sport=sport,
                market=market,
                selections=selections,
                odds_format=odds_format,  # type: ignore[arg-type]
            )
            for (event_id, bookmaker, sport, market, odds_format), selections in grouped.items()
        ]


class MockOddsClient:
    def __init__(self, snapshots: Iterable[ExternalOddsSnapshot]) -> None:
        self._snapshots = list(snapshots)

    def snapshots(self) -> list[ExternalOddsSnapshot]:
        return list(self._snapshots)
