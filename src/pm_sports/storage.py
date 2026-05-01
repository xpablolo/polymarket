"""DuckDB + Parquet-oriented storage facade with dependency-light fallback.

When duckdb is installed, tables are queried directly from Parquet files. In minimal
CI/smoke environments without duckdb/pyarrow, records are still persisted as JSONL
so the rest of the scaffold remains executable. Full research runs should install
requirements.txt to get real DuckDB + Parquet behavior.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


class Storage:
    def __init__(self, data_dir: str | Path = "data") -> None:
        self.data_dir = Path(data_dir)
        self.parquet_dir = self.data_dir / "parquet"
        self.raw_dir = self.data_dir / "raw"
        self.processed_dir = self.data_dir / "processed"
        for path in (self.parquet_dir, self.raw_dir, self.processed_dir):
            path.mkdir(parents=True, exist_ok=True)
        try:
            import duckdb  # type: ignore

            self._duckdb = duckdb
            self.backend = "duckdb"
        except Exception:
            self._duckdb = None
            self.backend = "jsonl-fallback"

    def connect(self):
        if self._duckdb is None:
            raise RuntimeError("duckdb is not installed. Run `python -m pip install -r requirements.txt`.")
        return self._duckdb.connect(str(self.data_dir / "research.duckdb"))

    def query(self, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
        with self.connect() as con:
            return con.execute(sql, params or []).fetchall()

    def save_markets(self, records: Iterable[Any]) -> Path:
        return self._save_records("markets", records)

    def load_markets(self) -> list[dict[str, Any]]:
        return self._load_records("markets")

    def save_orderbooks(self, records: Iterable[Any]) -> Path:
        return self._save_records("orderbooks", records)

    def load_orderbooks(self) -> list[dict[str, Any]]:
        return self._load_records("orderbooks")

    def save_external_odds(self, records: Iterable[Any]) -> Path:
        return self._save_records("external_odds", records)

    def load_external_odds(self) -> list[dict[str, Any]]:
        return self._load_records("external_odds")

    def save_signals(self, records: Iterable[Any]) -> Path:
        return self._save_records("signals", records)

    def load_signals(self) -> list[dict[str, Any]]:
        return self._load_records("signals")

    def save_trades(self, records: Iterable[Any]) -> Path:
        return self._save_records("paper_trades", records)

    def load_trades(self) -> list[dict[str, Any]]:
        return self._load_records("paper_trades")

    def _save_records(self, name: str, records: Iterable[Any]) -> Path:
        rows = [self._to_jsonable(record) for record in records]
        if self._duckdb is not None:
            # Avoid mandatory pandas/pyarrow imports in code paths that do not use storage.
            import pandas as pd  # type: ignore

            path = self.parquet_dir / f"{name}.parquet"
            frame = pd.DataFrame(rows)
            with self.connect() as con:
                con.register("records", frame)
                con.execute(f"COPY records TO '{path}' (FORMAT PARQUET)")
            return path
        path = self.parquet_dir / f"{name}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
        return path

    def _load_records(self, name: str) -> list[dict[str, Any]]:
        parquet_path = self.parquet_dir / f"{name}.parquet"
        jsonl_path = self.parquet_dir / f"{name}.jsonl"
        if self._duckdb is not None and parquet_path.exists():
            with self.connect() as con:
                return [dict(zip([d[0] for d in con.description], row, strict=True)) for row in con.execute(f"SELECT * FROM read_parquet('{parquet_path}')").fetchall()]
        if jsonl_path.exists():
            return [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return []

    def _to_jsonable(self, value: Any) -> Any:
        if is_dataclass(value):
            value = asdict(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {str(key): self._to_jsonable(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._to_jsonable(item) for item in value]
        return value
