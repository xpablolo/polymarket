"""The Odds API esports sports-key discovery, read-only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pm_sports.clients.the_odds_api_client import TheOddsAPIClient
from pm_sports.config import EffectiveConfig
from pm_sports.research.esports.esports_market_parsing import ESPORTS_KEYWORDS, infer_game_title, is_esports_text
from pm_sports.research.esports.esports_reports import markdown_table, write_report_bundle


def discover_esports_sports(
    *,
    provider: str,
    config: EffectiveConfig,
    mock: bool = False,
    mock_fixture_path: str | Path | None = None,
) -> dict[str, Any]:
    if provider != "the_odds_api":
        raise ValueError(f"unsupported provider: {provider}")
    fixture_path = mock_fixture_path or "data/examples/the_odds_api_esports_sports_mock.json"
    client = TheOddsAPIClient(mock=mock, timeout=config.data_collection_request_timeout_seconds, mock_fixture_path=fixture_path)
    raw = _get_sports(client, fixture_path if mock else None)
    rows = normalize_sports_rows(raw)
    filtered = [row for row in rows if row["is_esports_candidate"]]
    metrics = {
        "sports_total": len(rows),
        "sports_filtered": len(filtered),
        "active_filtered": sum(1 for row in filtered if row.get("active") is True),
        "coverage_sufficient": bool(filtered),
        "provider_status": "HAS_COVERAGE" if filtered else "NO_COVERAGE",
        "rate_limit_remaining": (client.last_response_headers_safe or {}).get("x-requests-remaining") or (client.last_response_headers_safe or {}).get("x-ratelimit-remaining") or "",
    }
    md = "\n".join([
        "# The Odds API esports sports discovery (read-only)",
        f"provider: `{provider}`",
        f"coverage_sufficient: `{metrics['coverage_sufficient']}`",
        f"provider_status: `{metrics['provider_status']}`",
        "",
        markdown_table(filtered[:100], ["key", "group", "title", "description", "active", "game_title"]),
        "",
        "Safety: provider sports endpoint only; no key printed/saved, no Polymarket auth, no orders.",
    ])
    paths = write_report_bundle(prefix="the_odds_api_esports_sports", rows=filtered, markdown=md, raw_payload=raw, config=config, parameters={"provider": provider, "mock": mock, "provider_mode": "mock" if mock else "real", "source_endpoints": ["The Odds API v4 /sports read-only"], "response_status_code": client.last_response_status_code, "response_headers_safe": client.last_response_headers_safe}, metrics=metrics, processed_latest_name="the_odds_api_esports_sports_latest.csv")
    return {"raw": raw, "rows": filtered, "all_rows": rows, "metrics": metrics, "paths": paths}


def normalize_sports_rows(raw: Any) -> list[dict[str, Any]]:
    sports = raw if isinstance(raw, list) else []
    rows: list[dict[str, Any]] = []
    for item in sports:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        title = str(item.get("title") or "")
        description = str(item.get("description") or "")
        group = str(item.get("group") or "")
        is_candidate = is_esports_text(key, title, description, group) or key.lower().startswith("esports_")
        rows.append({"key": key, "group": group, "title": title, "description": description, "active": item.get("active"), "has_outrights": item.get("has_outrights"), "is_esports_candidate": is_candidate, "game_title": infer_game_title(key, title, description, group)})
    return rows


def _get_sports(client: TheOddsAPIClient, fixture: str | Path | None) -> list[dict[str, Any]]:
    if client.mock and fixture:
        import json
        payload = json.loads(Path(fixture).read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else payload.get("sports", []) if isinstance(payload, dict) else []
    return client.get_sports()
