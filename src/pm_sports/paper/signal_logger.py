"""Signal logging helper for paper research."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pm_sports.schemas import Signal
from pm_sports.storage import Storage


class SignalLogger:
    def __init__(self, storage: Storage | str | Path = "data") -> None:
        self.storage = storage if isinstance(storage, Storage) else Storage(storage)

    def save(self, signals: Iterable[Signal | dict[str, Any]]) -> Path:
        return self.storage.save_signals(signals)

    def load(self) -> list[dict[str, Any]]:
        return self.storage.load_signals()


__all__ = ["SignalLogger"]
