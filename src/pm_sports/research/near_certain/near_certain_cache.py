"""Optional SQLite dedupe cache for near-certain scans."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS near_certain_alert_cache (
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    times_seen INTEGER NOT NULL,
    last_score REAL,
    last_price REAL,
    last_net_return REAL,
    PRIMARY KEY (market_id, token_id)
)
"""


def update_cache(rows: list[dict[str, Any]], *, data_dir: Path, dedupe_window_hours: float = 48.0, cache_path: Path | None = None) -> dict[str, Any]:
    cache_path = cache_path or (data_dir / "cache" / "near_certain_alert_cache.sqlite")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=dedupe_window_hours)
    seen_new = 0
    seen_repeat = 0
    with sqlite3.connect(cache_path) as conn:
        conn.execute(SCHEMA)
        for row in rows:
            market_id = str(row.get("market_id") or "")
            token_id = str(row.get("token_id") or "")
            if not market_id or not token_id:
                continue
            current = conn.execute("SELECT first_seen,last_seen,times_seen FROM near_certain_alert_cache WHERE market_id=? AND token_id=?", (market_id, token_id)).fetchone()
            if current:
                first_seen, last_seen, times_seen = current
                last_dt = _parse_dt(last_seen) or now
                within = last_dt >= cutoff
                row["cache_status"] = "repeat_within_window" if within else "repeat_after_window"
                row["already_seen_recently"] = within
                row["should_alert"] = not within
                row["times_seen"] = int(times_seen) + 1
                seen_repeat += 1
                conn.execute(
                    "UPDATE near_certain_alert_cache SET last_seen=?, times_seen=?, last_score=?, last_price=?, last_net_return=? WHERE market_id=? AND token_id=?",
                    (now.isoformat(), int(times_seen) + 1, _num(row.get("confidence_score")), _num(row.get("best_ask")), _num(row.get("net_return_if_correct")), market_id, token_id),
                )
            else:
                row["cache_status"] = "new"
                row["already_seen_recently"] = False
                row["should_alert"] = True
                row["times_seen"] = 1
                seen_new += 1
                conn.execute(
                    "INSERT INTO near_certain_alert_cache VALUES (?,?,?,?,?,?,?,?)",
                    (market_id, token_id, now.isoformat(), now.isoformat(), 1, _num(row.get("confidence_score")), _num(row.get("best_ask")), _num(row.get("net_return_if_correct"))),
                )
        conn.commit()
    return {"cache_path": str(cache_path), "cache_new": seen_new, "cache_repeated": seen_repeat, "dedupe_window_hours": dedupe_window_hours}


def _parse_dt(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except Exception:
        return None
