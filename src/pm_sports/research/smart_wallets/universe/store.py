"""Incremental storage for universe-scale smart-wallet research campaigns.

The store prefers Parquet plus a small DuckDB catalog when ``pyarrow`` and
``duckdb`` are importable. It falls back to CSV without failing collection. All
files are local diagnostic artifacts; no authenticated endpoints or trading
surfaces are used here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from pm_sports.research.smart_wallets.universe.aggregation import TRADE_COLUMNS, dedupe_trades, normalize_trades


def pyarrow_available() -> bool:
    try:
        import pyarrow  # noqa: F401
    except Exception:
        return False
    return True


def duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
    except Exception:
        return False
    return True


def storage_capabilities() -> dict[str, bool | str]:
    parquet = pyarrow_available()
    duck = duckdb_available()
    return {
        "pyarrow_available": parquet,
        "duckdb_available": duck,
        "preferred_table_format": "parquet" if parquet else "csv",
        "duckdb_catalog_enabled": bool(parquet and duck),
    }


@dataclass(slots=True)
class UniverseStore:
    """Local append-friendly campaign store with checkpoint/resume support."""

    campaign_dir: str | Path
    use_parquet: bool | None = None
    resume: bool = False
    chunks_dir: Path = field(init=False)
    metadata_dir: Path = field(init=False)
    checkpoint_path: Path = field(init=False)
    backend: str = field(init=False)
    seen_trade_keys: set[str] = field(default_factory=set, init=False)

    def __post_init__(self) -> None:
        root = Path(self.campaign_dir)
        root.mkdir(parents=True, exist_ok=True)
        self.chunks_dir = root / "chunks"
        self.metadata_dir = root / "metadata"
        self.chunks_dir.mkdir(parents=True, exist_ok=True)
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = root / "universe_checkpoint.json"
        parquet_ok = pyarrow_available()
        self.backend = "parquet" if (parquet_ok and self.use_parquet is not False) else "csv"
        if self.resume:
            self.seen_trade_keys = self.load_existing_trade_keys()

    @property
    def campaign_path(self) -> Path:
        return Path(self.campaign_dir)

    @property
    def final_trades_path(self) -> Path:
        suffix = "parquet" if self.backend == "parquet" else "csv"
        return self.campaign_path / f"universe_trades.{suffix}"

    def load_checkpoint(self) -> dict[str, Any]:
        if not self.checkpoint_path.exists():
            return {}
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"checkpoint_load_error": f"{type(exc).__name__}: {exc}"}
        return data if isinstance(data, dict) else {}

    def save_checkpoint(self, payload: dict[str, Any]) -> None:
        data = dict(payload)
        data["updated_at"] = now_iso()
        data.setdefault("storage_backend", self.backend)
        _write_json_atomic(self.checkpoint_path, data)

    def append_trades(self, trades: pd.DataFrame | list[dict[str, Any]], *, condition_id: str, market_index: int) -> dict[str, Any]:
        """Normalize, globally dedupe, and write one bounded market chunk."""
        normalized = normalize_trades(trades)
        input_rows = len(normalized)
        if normalized.empty:
            return {"input_rows": input_rows, "new_rows": 0, "duplicate_rows": 0, "chunk_path": ""}
        normalized["source_market_index"] = market_index
        deduped = dedupe_trades(normalized)
        if self.seen_trade_keys:
            mask = ~deduped["trade_key"].astype(str).isin(self.seen_trade_keys)
            new_rows = deduped[mask].copy()
        else:
            new_rows = deduped.copy()
        duplicate_rows = input_rows - len(new_rows)
        if new_rows.empty:
            return {"input_rows": input_rows, "new_rows": 0, "duplicate_rows": duplicate_rows, "chunk_path": ""}
        self.seen_trade_keys.update(new_rows["trade_key"].astype(str).tolist())
        chunk_path = self._chunk_path(market_index=market_index, condition_id=condition_id, stem="trades")
        write_table(new_rows, chunk_path, backend=self.backend)
        return {"input_rows": input_rows, "new_rows": len(new_rows), "duplicate_rows": duplicate_rows, "chunk_path": str(chunk_path)}

    def load_existing_trade_keys(self) -> set[str]:
        keys: set[str] = set()
        for path in sorted([*self.chunks_dir.glob("trades_*.parquet"), *self.chunks_dir.glob("trades_*.csv")]):
            frame = read_table(path)
            if not frame.empty and "trade_key" in frame.columns:
                keys.update(frame["trade_key"].dropna().astype(str).tolist())
        if not keys and self.final_trades_path.exists():
            frame = read_table(self.final_trades_path)
            if not frame.empty and "trade_key" in frame.columns:
                keys.update(frame["trade_key"].dropna().astype(str).tolist())
        return keys

    def read_trade_chunks(self) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        for path in sorted([*self.chunks_dir.glob("trades_*.parquet"), *self.chunks_dir.glob("trades_*.csv")]):
            frame = read_table(path)
            if not frame.empty:
                frames.append(frame)
        if not frames:
            return pd.DataFrame(columns=[*TRADE_COLUMNS, "trade_key", "gross_volume"])
        return pd.concat(frames, ignore_index=True, sort=False)

    def finalize_trades(self) -> tuple[pd.DataFrame, Path]:
        trades = dedupe_trades(self.read_trade_chunks())
        write_table(trades, self.final_trades_path, backend=self.backend)
        return trades, self.final_trades_path

    def write_discovered_markets(self, frame: pd.DataFrame) -> Path:
        path = self.campaign_path / "discovered_markets.csv"
        frame.to_csv(path, index=False)
        return path

    def write_market_summary(self, frame: pd.DataFrame) -> Path:
        path = self.campaign_path / "universe_market_collection_summary.csv"
        frame.to_csv(path, index=False)
        return path

    def write_wallets_raw(self, trades: pd.DataFrame) -> Path:
        path = self.campaign_path / "universe_wallets_raw.csv"
        if trades is None or trades.empty or "proxy_wallet" not in trades.columns:
            pd.DataFrame(columns=["proxy_wallet", "first_seen_condition_id", "last_seen_condition_id", "raw_trade_rows"]).to_csv(path, index=False)
            return path
        rows = []
        for wallet, group in trades.groupby("proxy_wallet", sort=True):
            if not str(wallet).strip():
                continue
            rows.append(
                {
                    "proxy_wallet": wallet,
                    "first_seen_condition_id": str(group.iloc[0].get("condition_id", "")),
                    "last_seen_condition_id": str(group.iloc[-1].get("condition_id", "")),
                    "raw_trade_rows": len(group),
                    "n_markets_seen_raw": group.get("condition_id", pd.Series(dtype=str)).astype(str).nunique(),
                }
            )
        pd.DataFrame(rows).to_csv(path, index=False)
        return path

    def write_errors(self, errors: list[dict[str, Any]]) -> Path:
        path = self.campaign_path / "universe_errors.csv"
        columns = ["condition_id", "market_index", "page_index", "offset", "status", "error", "message"]
        pd.DataFrame(errors, columns=columns if not errors else None).to_csv(path, index=False)
        return path

    def write_metadata(self, metadata: dict[str, Any]) -> Path:
        path = self.campaign_path / "universe_campaign_metadata.json"
        data = dict(metadata)
        data.setdefault("storage_capabilities", storage_capabilities())
        data.setdefault("storage_backend", self.backend)
        _write_json_atomic(path, data)
        return path

    def write_duckdb_catalog(self, table_paths: dict[str, Path]) -> Path | None:
        """Create a tiny DuckDB database with views over Parquet outputs when available."""
        if self.backend != "parquet" or not duckdb_available():
            return None
        import duckdb

        db_path = self.campaign_path / "universe.duckdb"
        con = duckdb.connect(str(db_path))
        try:
            for name, path in table_paths.items():
                if not path.exists() or path.suffix != ".parquet":
                    continue
                view_name = _safe_sql_identifier(name)
                escaped_path = str(path).replace("'", "''")
                con.execute(f"CREATE OR REPLACE VIEW {view_name} AS SELECT * FROM read_parquet('{escaped_path}')")
        finally:
            con.close()
        return db_path

    def _chunk_path(self, *, market_index: int, condition_id: str, stem: str) -> Path:
        suffix = "parquet" if self.backend == "parquet" else "csv"
        safe = "".join(ch for ch in str(condition_id) if ch.isalnum())[:16] or "condition"
        return self.chunks_dir / f"{stem}_{market_index:05d}_{safe}.{suffix}"


def write_table(frame: pd.DataFrame, path: Path, *, backend: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if backend == "parquet" and path.suffix == ".parquet":
        frame.to_parquet(path, index=False)
        return
    frame.to_csv(path, index=False)


def read_table(path: str | Path) -> pd.DataFrame:
    file_path = Path(path)
    if not file_path.exists():
        return pd.DataFrame()
    try:
        if file_path.suffix == ".parquet":
            return pd.read_parquet(file_path)
        return pd.read_csv(file_path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    except Exception as exc:  # defensive metadata; caller can continue safely
        return pd.DataFrame([{"_load_error": f"{type(exc).__name__}: {exc}", "_path": str(file_path)}])


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
    tmp.replace(path)


def _safe_sql_identifier(value: str) -> str:
    clean = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in value.strip().lower())
    if not clean:
        clean = "table_view"
    if clean[0].isdigit():
        clean = f"t_{clean}"
    return clean
