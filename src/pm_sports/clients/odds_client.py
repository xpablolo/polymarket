"""External odds client interfaces and CSV/mock implementations."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from pm_sports.clients.odds import MockOddsClient
from pm_sports.data.loaders import load_external_odds_csv
from pm_sports.math.odds_math import external_odds_group_key
from pm_sports.schemas import ExternalOddsSnapshot


class OddsClient(Protocol):
    def snapshots(self) -> list[ExternalOddsSnapshot]: ...


class OddsCSVClient:
    """Read local external odds CSV rows using the FASE 3A schema."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def rows(self) -> list[dict]:
        return load_external_odds_csv(self.path)

    def snapshots(self) -> list[ExternalOddsSnapshot]:
        grouped: dict[tuple, dict[str, float]] = {}
        first_rows: dict[tuple, dict] = {}
        for row in self.rows():
            key = external_odds_group_key(row)
            if row.get("implied_prob_devigged") is None:
                continue
            grouped.setdefault(key, {})[str(row["outcome"])] = float(row["decimal_odds"])
            first_rows.setdefault(key, row)
        snapshots: list[ExternalOddsSnapshot] = []
        for key, selections in grouped.items():
            row = first_rows[key]
            snapshots.append(
                ExternalOddsSnapshot(
                    event_id=str(row.get("event_id_external") or row.get("event_name") or key[0]),
                    bookmaker=str(row.get("bookmaker", "")),
                    sport=str(row.get("sport", "")),
                    market=str(row.get("market_type", "")),
                    selections=selections,
                    odds_format="decimal",
                    raw={"csv_rows": [r for r in self.rows() if external_odds_group_key(r) == key]},
                )
            )
        return snapshots


__all__ = ["OddsClient", "OddsCSVClient", "MockOddsClient"]
