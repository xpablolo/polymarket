"""Bounded market discovery for universe-scale smart-wallet research.

Discovery is deliberately conservative and resumable-friendly. It starts from
known/local condition IDs and optionally asks public Gamma endpoints with bounded
pages. Gamma failures are metadata, not hard failures.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd

GAMMA_BASE_URL = "https://gamma-api.polymarket.com"
CONDITION_ID_RE = re.compile(r"0x[a-fA-F0-9]{64}")
DEFAULT_MAX_MARKETS = 500
MAX_DISCOVERY_MARKETS_CAP = 10_000
MAX_LOCAL_FILES = 2_000
MAX_TEXT_BYTES = 2_000_000
MAX_GAMMA_PAGES = 25
GAMMA_PAGE_SIZE = 500

KNOWN_CONDITION_IDS = [
    "0x874ebda8777785b3ab9cf2348d6356e6b4e3c802e621587f491642650927424a",
    "0xbd1b3673631c04c69b8be73c9f22c3cbe8aadc5c9a2b6c624d730256ce06ed35",
    "0x39acfa13ac6e8b00833ad24afabcb4df7527858c6e7b1b7a12850e315f4cc91a",
    "0x435080a9623e38259b03f476c956ca9e3cfa986fcaa13f25b08cc4d880081994",
    "0x68abe83b08646be0803605ddb574725e58118d39645eb86279ce8eb2debb8c31",
    "0x75cd8d46b4badb73ad2343738f4620537000c1842b67efc62d768f6bfd8a9415",
    "0x8e51213b3fb73501a9f4d7594a207847b384c458446e876e9964f30a8d64db90",
    "0xaec2f3ee61324ce369256cafbc24846363f2c8ce4480caa60426f1284d24311e",
    "0xcc49adab5b982e3a6c989eb967dbc3a919207df6e2f03160506d3148c2908afd",
]

DISCOVERED_MARKET_COLUMNS = [
    "condition_id",
    "question",
    "title",
    "slug",
    "category",
    "active",
    "closed",
    "volume",
    "liquidity",
    "start_time",
    "end_time",
    "close_time",
    "clob_token_ids",
    "source",
    "selected_for_collection",
    "reason",
]


@dataclass(slots=True)
class DiscoveryConfig:
    project_root: str | Path = "."
    market_source: str = "both"  # local|gamma|both
    categories: list[str] = field(default_factory=list)
    max_markets: int = DEFAULT_MAX_MARKETS
    min_volume: float = 0.0
    include_closed: bool = False
    output_dir: str | Path | None = None
    known_condition_ids: list[str] = field(default_factory=lambda: list(KNOWN_CONDITION_IDS))
    local_roots: list[str | Path] = field(default_factory=lambda: ["data/raw", "data/processed", "data/reports"])
    max_local_files: int = MAX_LOCAL_FILES
    max_gamma_pages: int = MAX_GAMMA_PAGES
    gamma_timeout: float = 20.0


def discover_markets(config: DiscoveryConfig) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Discover market condition IDs and write ``discovered_markets.csv`` when requested."""
    market_source = str(config.market_source or "both").strip().lower()
    if market_source not in {"local", "gamma", "both"}:
        market_source = "both"
    max_markets = _bounded_int(config.max_markets, default=DEFAULT_MAX_MARKETS, minimum=1, maximum=MAX_DISCOVERY_MARKETS_CAP)
    categories = _normalize_categories(config.categories)
    metadata: dict[str, Any] = {
        "market_source_requested": config.market_source,
        "market_source_effective": market_source,
        "max_markets": max_markets,
        "categories": categories,
        "min_volume": float(config.min_volume or 0.0),
        "include_closed": bool(config.include_closed),
        "sources": {},
        "warnings": [],
    }

    rows: list[dict[str, Any]] = []
    for condition_id in config.known_condition_ids:
        if str(condition_id).strip():
            rows.append(
                _empty_market_row(
                    condition_id=str(condition_id).strip(),
                    source="known",
                    reason="existing known condition_id seed",
                    selected=True,
                )
            )
    metadata["sources"]["known"] = {"rows": len(rows)}

    if market_source in {"local", "both"}:
        local_rows, local_meta = discover_local_markets(
            project_root=Path(config.project_root),
            local_roots=config.local_roots,
            max_files=config.max_local_files,
        )
        rows.extend(local_rows)
        metadata["sources"]["local"] = local_meta

    if market_source in {"gamma", "both"}:
        gamma_rows, gamma_meta = discover_gamma_markets(
            max_markets=max_markets,
            include_closed=config.include_closed,
            timeout=config.gamma_timeout,
            max_pages=config.max_gamma_pages,
        )
        rows.extend(gamma_rows)
        metadata["sources"]["gamma"] = gamma_meta
        if gamma_meta.get("status") != "ok":
            metadata["warnings"].append("GAMMA_DISCOVERY_UNAVAILABLE_OR_PARTIAL")

    discovered = _merge_market_rows(rows)
    discovered = _select_markets(
        discovered,
        max_markets=max_markets,
        categories=categories,
        min_volume=float(config.min_volume or 0.0),
        include_closed=bool(config.include_closed),
    )
    metadata["discovered_rows"] = int(len(discovered))
    metadata["selected_rows"] = int(discovered.get("selected_for_collection", pd.Series(dtype=bool)).astype(bool).sum()) if not discovered.empty else 0
    metadata["selected_condition_ids"] = discovered.loc[discovered["selected_for_collection"].astype(bool), "condition_id"].head(max_markets).tolist() if not discovered.empty else []

    if config.output_dir is not None:
        output = Path(config.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        discovered.to_csv(output / "discovered_markets.csv", index=False)
        (output / "discovered_markets_metadata.json").write_text(json.dumps(metadata, indent=2, sort_keys=True, default=str), encoding="utf-8")
    return discovered, metadata


def discover_local_markets(*, project_root: Path, local_roots: list[str | Path], max_files: int = MAX_LOCAL_FILES) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Discover condition IDs from bounded local report/raw/processed files."""
    rows: list[dict[str, Any]] = []
    files_seen = 0
    files_scanned = 0
    errors: list[str] = []
    allowed_suffixes = {".csv", ".json", ".jsonl", ".md", ".txt"}
    for root_value in local_roots:
        root = Path(root_value)
        if not root.is_absolute():
            root = project_root / root
        if not root.exists() or not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if files_seen >= max_files:
                break
            if not path.is_file() or path.suffix.lower() not in allowed_suffixes:
                continue
            if _skip_path(path):
                continue
            files_seen += 1
            try:
                file_rows = _markets_from_file(path)
            except Exception as exc:  # continue local discovery safely
                errors.append(f"{path}: {type(exc).__name__}: {exc}")
                continue
            files_scanned += 1
            rows.extend(file_rows)
    return rows, {"status": "ok", "files_seen": files_seen, "files_scanned": files_scanned, "rows": len(rows), "errors_sample": errors[:10]}


def discover_gamma_markets(
    *,
    max_markets: int,
    include_closed: bool,
    timeout: float,
    max_pages: int = MAX_GAMMA_PAGES,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Discover markets from public Gamma API with bounded pages.

    The endpoint shape is not treated as guaranteed. Any HTTP/parse failure is
    returned in metadata and the caller continues with known/local discovery.
    """
    rows: list[dict[str, Any]] = []
    pages_attempted = 0
    page_size = min(GAMMA_PAGE_SIZE, max(1, max_markets))
    page_cap = min(max_pages, max(1, math.ceil(max_markets / page_size) + 2))
    errors: list[dict[str, Any]] = []
    for page_index in range(page_cap):
        offset = page_index * page_size
        pages_attempted += 1
        params = {"limit": page_size, "offset": offset, "closed": str(bool(include_closed)).lower()}
        try:
            payload = _gamma_get_json("/markets", params=params, timeout=timeout)
        except Exception as exc:
            errors.append({"page_index": page_index, "offset": offset, "error": f"{type(exc).__name__}: {exc}"})
            break
        page_rows = _gamma_payload_rows(payload)
        if not page_rows:
            break
        for item in page_rows:
            row = _market_from_gamma_row(item)
            if row.get("condition_id"):
                rows.append(row)
        if len(page_rows) < page_size or len(rows) >= max_markets * 2:
            break
    status = "ok" if not errors else ("partial" if rows else "failed")
    return rows, {"status": status, "pages_attempted": pages_attempted, "rows": len(rows), "errors": errors[:5]}


def selected_condition_ids(discovered: pd.DataFrame, max_markets: int | None = None) -> list[str]:
    if discovered is None or discovered.empty or "condition_id" not in discovered.columns:
        return []
    frame = discovered.copy()
    if "selected_for_collection" in frame.columns:
        frame = frame[frame["selected_for_collection"].astype(bool)]
    values = [str(value).strip() for value in frame["condition_id"].dropna().tolist() if str(value).strip()]
    values = list(dict.fromkeys(values))
    return values[:max_markets] if max_markets is not None else values


def _markets_from_file(path: Path) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _markets_from_csv(path)
    text = _read_bounded_text(path)
    rows = [_empty_market_row(condition_id=cid, source="local", reason=f"regex in {path.name}", selected=True) for cid in _condition_ids_from_text(text)]
    if suffix in {".json", ".jsonl"}:
        rows.extend(_markets_from_json_text(text, path))
    return rows


def _markets_from_csv(path: Path) -> list[dict[str, Any]]:
    try:
        frame = pd.read_csv(path, nrows=10_000)
    except pd.errors.EmptyDataError:
        return []
    if frame.empty:
        return []
    frame = _normalize_columns(frame)
    rows: list[dict[str, Any]] = []
    if "condition_id" in frame.columns:
        for _, item in frame.dropna(subset=["condition_id"]).iterrows():
            condition_id = str(item.get("condition_id") or "").strip()
            if not CONDITION_ID_RE.fullmatch(condition_id):
                continue
            row = _row_to_market(item.to_dict(), source="local", reason=f"csv columns in {path.name}")
            rows.append(row)
    if not rows:
        text = _read_bounded_text(path)
        rows.extend(_empty_market_row(condition_id=cid, source="local", reason=f"regex in {path.name}", selected=True) for cid in _condition_ids_from_text(text))
    return rows


def _markets_from_json_text(text: str, path: Path) -> list[dict[str, Any]]:
    if not text.strip() or len(text) > MAX_TEXT_BYTES:
        return []
    rows: list[dict[str, Any]] = []
    try:
        if path.suffix.lower() == ".jsonl":
            payload: Any = [json.loads(line) for line in text.splitlines() if line.strip()][:10_000]
        else:
            payload = json.loads(text)
    except Exception:
        return []
    for item in _walk_dicts(payload, cap=10_000):
        row = _row_to_market(item, source="local", reason=f"json fields in {path.name}")
        if row.get("condition_id"):
            rows.append(row)
    return rows


def _row_to_market(raw: dict[str, Any], *, source: str, reason: str) -> dict[str, Any]:
    row = _normalize_dict_keys(raw)
    condition_id = _first(row, "condition_id", "conditionid", "market", "market_id")
    condition_id = str(condition_id or "").strip()
    if not CONDITION_ID_RE.fullmatch(condition_id):
        return {}
    return {
        "condition_id": condition_id,
        "question": str(_first(row, "question", "title") or ""),
        "title": str(_first(row, "title", "question") or ""),
        "slug": str(_first(row, "slug", "market_slug") or ""),
        "category": str(_first(row, "category", "category_slug", "tag", "tag_slug") or ""),
        "active": _first(row, "active", "is_active"),
        "closed": _first(row, "closed", "is_closed"),
        "volume": _numeric(_first(row, "volume", "volume_num", "volume_numeric")),
        "liquidity": _numeric(_first(row, "liquidity", "liquidity_num", "liquidity_numeric")),
        "start_time": str(_first(row, "start_time", "start_date", "startdate") or ""),
        "end_time": str(_first(row, "end_time", "end_date", "enddate") or ""),
        "close_time": str(_first(row, "close_time", "closed_time", "close_date") or ""),
        "clob_token_ids": _stringify_token_ids(_first(row, "clob_token_ids", "clobtokenids", "tokens", "token_ids")),
        "source": source,
        "selected_for_collection": True,
        "reason": reason,
    }


def _market_from_gamma_row(raw: dict[str, Any]) -> dict[str, Any]:
    row = _normalize_dict_keys(raw)
    condition_id = str(_first(row, "condition_id", "conditionid") or "").strip()
    if not CONDITION_ID_RE.fullmatch(condition_id):
        return {}
    category = str(_first(row, "category", "category_slug", "tag", "tag_slug") or "")
    if not category:
        tags = raw.get("tags") if isinstance(raw, dict) else None
        if isinstance(tags, list) and tags:
            category = str(_first(_normalize_dict_keys(tags[0]) if isinstance(tags[0], dict) else {}, "label", "slug") or "")
    return {
        "condition_id": condition_id,
        "question": str(_first(row, "question", "title") or ""),
        "title": str(_first(row, "title", "question") or ""),
        "slug": str(_first(row, "slug") or ""),
        "category": category,
        "active": _first(row, "active"),
        "closed": _first(row, "closed"),
        "volume": _numeric(_first(row, "volume", "volume_num", "volume24hr", "volume24hrclob")),
        "liquidity": _numeric(_first(row, "liquidity", "liquidity_num", "liquidityclob")),
        "start_time": str(_first(row, "start_time", "startdate", "start_date") or ""),
        "end_time": str(_first(row, "end_time", "enddate", "end_date") or ""),
        "close_time": str(_first(row, "close_time", "closed_time") or ""),
        "clob_token_ids": _stringify_token_ids(_first(row, "clob_token_ids", "clobtokenids", "token_ids", "tokens")),
        "source": "gamma",
        "selected_for_collection": True,
        "reason": "public gamma discovery",
    }


def _merge_market_rows(rows: list[dict[str, Any]]) -> pd.DataFrame:
    valid_rows = [row for row in rows if row and row.get("condition_id")]
    if not valid_rows:
        return pd.DataFrame(columns=DISCOVERED_MARKET_COLUMNS)
    merged: dict[str, dict[str, Any]] = {}
    source_order = {"known": 0, "local": 1, "gamma": 2}
    for row in valid_rows:
        cid = str(row.get("condition_id") or "").strip()
        if not cid:
            continue
        existing = merged.get(cid)
        if existing is None:
            merged[cid] = {column: row.get(column, "") for column in DISCOVERED_MARKET_COLUMNS}
            continue
        old_source = str(existing.get("source") or "")
        new_source = str(row.get("source") or "")
        if new_source and new_source not in old_source.split("+"):
            existing["source"] = "+".join(part for part in [old_source, new_source] if part)
        reasons = [str(existing.get("reason") or ""), str(row.get("reason") or "")]
        existing["reason"] = "; ".join(dict.fromkeys(part for part in reasons if part))
        for column in DISCOVERED_MARKET_COLUMNS:
            if column in {"condition_id", "source", "reason", "selected_for_collection"}:
                continue
            current = existing.get(column)
            incoming = row.get(column)
            if _is_blank(current) and not _is_blank(incoming):
                existing[column] = incoming
            elif column in {"volume", "liquidity"} and _numeric(incoming) > _numeric(current):
                existing[column] = incoming
        existing["selected_for_collection"] = bool(existing.get("selected_for_collection")) or bool(row.get("selected_for_collection"))
    frame = pd.DataFrame(list(merged.values())).reindex(columns=DISCOVERED_MARKET_COLUMNS)
    frame["_source_rank"] = frame["source"].astype(str).map(lambda value: max(source_order.get(part, 0) for part in value.split("+") if part) if value else 0)
    frame["volume"] = pd.to_numeric(frame["volume"], errors="coerce").fillna(0.0)
    frame["liquidity"] = pd.to_numeric(frame["liquidity"], errors="coerce").fillna(0.0)
    frame = frame.sort_values(["selected_for_collection", "volume", "liquidity", "_source_rank"], ascending=[False, False, False, False]).drop(columns=["_source_rank"])
    return frame.reset_index(drop=True)


def _select_markets(frame: pd.DataFrame, *, max_markets: int, categories: list[str], min_volume: float, include_closed: bool) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame(columns=DISCOVERED_MARKET_COLUMNS)
    selected = []
    selected_count = 0
    for _, row in frame.iterrows():
        reasons: list[str] = []
        include = True
        category = str(row.get("category") or "").strip().lower()
        if categories and category and category not in categories:
            include = False
            reasons.append("category filtered")
        elif categories and not category:
            # Unknown category is kept for known/local seeds; public APIs often
            # omit category in older artifacts.
            reasons.append("category unknown kept")
        volume = _numeric(row.get("volume"))
        if min_volume > 0 and volume < min_volume:
            include = False
            reasons.append(f"volume<{min_volume:g}")
        closed = _truthy(row.get("closed"))
        active = _truthy(row.get("active"))
        if not include_closed and closed and not active:
            include = False
            reasons.append("closed filtered")
        if include and selected_count >= max_markets:
            include = False
            reasons.append("max_markets cap")
        if include:
            selected_count += 1
            reasons.append("selected within bounded caps")
        out = row.to_dict()
        out["selected_for_collection"] = bool(include)
        base_reason = str(out.get("reason") or "").strip()
        out["reason"] = "; ".join([part for part in [base_reason, *reasons] if part])
        selected.append(out)
    return pd.DataFrame(selected).reindex(columns=DISCOVERED_MARKET_COLUMNS)


def _empty_market_row(*, condition_id: str, source: str, reason: str, selected: bool) -> dict[str, Any]:
    return {
        "condition_id": condition_id,
        "question": "",
        "title": "",
        "slug": "",
        "category": "",
        "active": "",
        "closed": "",
        "volume": 0.0,
        "liquidity": 0.0,
        "start_time": "",
        "end_time": "",
        "close_time": "",
        "clob_token_ids": "",
        "source": source,
        "selected_for_collection": bool(selected),
        "reason": reason,
    }


def _gamma_get_json(path: str, *, params: dict[str, Any], timeout: float) -> Any:
    query = urlencode({key: value for key, value in params.items() if value is not None})
    url = f"{GAMMA_BASE_URL.rstrip('/')}{path}?{query}"
    req = Request(url, headers={"User-Agent": "pm-sports-research/0.1"}, method="GET")
    try:
        with urlopen(req, timeout=timeout) as response:  # noqa: S310 - public read-only Gamma endpoint
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        raise RuntimeError(f"Gamma GET {path} HTTP {exc.code}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Gamma GET {path} failed: {exc}") from exc
    return json.loads(body) if body.strip() else []


def _gamma_payload_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ["data", "markets", "results"]:
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _normalize_categories(values: list[str] | str | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        parts = values.split(",")
    else:
        parts = []
        for value in values:
            parts.extend(str(value).split(","))
    return sorted({part.strip().lower() for part in parts if part.strip()})


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        out = default
    return max(minimum, min(maximum, out))


def _condition_ids_from_text(text: str) -> list[str]:
    return list(dict.fromkeys(match.group(0).lower() for match in CONDITION_ID_RE.finditer(text or "")))


def _read_bounded_text(path: Path) -> str:
    with path.open("rb") as handle:
        data = handle.read(MAX_TEXT_BYTES + 1)
    return data[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore")


def _skip_path(path: Path) -> bool:
    parts = {part.lower() for part in path.parts}
    return "__pycache__" in parts or ".pytest_cache" in parts or ".git" in parts


def _walk_dicts(payload: Any, *, cap: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    stack = [payload]
    while stack and len(rows) < cap:
        item = stack.pop()
        if isinstance(item, dict):
            rows.append(item)
            stack.extend(value for value in item.values() if isinstance(value, (dict, list)))
        elif isinstance(item, list):
            stack.extend(item[:cap])
    return rows


def _normalize_columns(frame: pd.DataFrame) -> pd.DataFrame:
    df = frame.copy()
    aliases = {
        "conditionid": "condition_id",
        "market": "condition_id",
        "market_id": "condition_id",
        "question_title": "title",
        "market_slug": "slug",
        "category_slug": "category",
    }
    renamed: list[str] = []
    seen: dict[str, int] = {}
    for column in df.columns:
        base = aliases.get(_to_snake(str(column)), _to_snake(str(column)))
        count = seen.get(base, 0)
        seen[base] = count + 1
        renamed.append(base if count == 0 else f"{base}_{count + 1}")
    df.columns = renamed
    return df


def _normalize_dict_keys(raw: dict[str, Any]) -> dict[str, Any]:
    return {_to_snake(str(key)): value for key, value in raw.items()}


def _to_snake(value: str) -> str:
    stripped = value.strip()
    stripped = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stripped)
    stripped = re.sub(r"[^0-9a-zA-Z]+", "_", stripped)
    stripped = re.sub(r"_+", "_", stripped).strip("_").lower()
    return stripped


def _first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if not _is_blank(value):
            return value
    return None


def _numeric(value: Any) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(out) or math.isinf(out):
        return 0.0
    return out


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return str(value).strip().lower() in {"true", "1", "yes", "y", "active"}


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip() == ""


def _stringify_token_ids(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return ";".join(str(item) for item in value)
    try:
        return json.dumps(value, sort_keys=True)
    except TypeError:
        return str(value)
