"""Paper-trade persistence helpers built on the Storage facade."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pm_sports.schemas import PaperTrade
from pm_sports.storage import Storage


class TradesStore:
    def __init__(self, storage: Storage | str | Path = "data") -> None:
        self.storage = storage if isinstance(storage, Storage) else Storage(storage)

    def save(self, trades: Iterable[PaperTrade | dict[str, Any]]) -> Path:
        return self.storage.save_trades(trades)

    def load(self) -> list[dict[str, Any]]:
        return self.storage.load_trades()


__all__ = ["TradesStore"]
