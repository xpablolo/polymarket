"""Polymarket public esports universe discovery. Read-only."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from pm_sports.clients.polymarket_clob import CLOBReadOnlyClient, RetryPolicy as CLOBRetryPolicy
from pm_sports.clients.polymarket_gamma import PolymarketGammaClient, RetryPolicy as GammaRetryPolicy
from pm_sports.config import EffectiveConfig
from pm_sports.data.market_universe import flatten_event_markets, normalize_market
from pm_sports.data.orderbook_store import collect_orderbook_snapshots
from pm_sports.research.esports.esports_market_parsing import esports_keyword_hits, is_esports_text, parse_esports_market, subtype_supported
from pm_sports.research.esports.esports_reports import esports_processed_dir, esports_reports_dir, markdown_table, utc_stamp, write_csv, write_json, write_jsonl, write_report_bundle

SLUG_SEEDS = [
    "esports", "cs2", "counter-strike", "league-of-legends", "lol", "valorant", "dota", "dota-2",
    "call-of-duty", "overwatch", "rocket-league", "starcraft", "honor-of-kings", "blast", "esl", "iem",
    "pgl", "vct", "lck", "lpl", "lec", "lcs",
]
MARKET_COLUMNS = [
    "market_id", "event_id", "slug", "question", "description", "rules", "tags", "category", "sport_raw",
    "game_title", "esport_league", "tournament", "team_a", "team_b", "market_type", "market_subtype",
    "map_number", "line", "handicap", "outcomes", "clob_token_ids", "clobTokenIds", "start_time", "end_time",
    "liquidity", "volume_24h", "enable_order_book", "active", "closed", "raw_json", "discovery_source",
    "discovery_confidence", "rejection_reason", "esports_supported_for_matching",
]


def collect_esports_markets_and_orderbooks(
    *,
    config: EffectiveConfig,
    market_limit: int = 500,
    event_limit: int | None = None,
    orderbook_limit: int = 200,
    include_sports_metadata: bool = False,
    include_tags: bool = False,
    include_slug_seeds: bool = False,
) -> dict[str, Any]:
    run_config = replace(
        config,
        data_collection_sports_only=False,
        data_collection_football_only=False,
        data_collection_market_limit=max(1, int(max(market_limit, event_limit or 0))),
        data_collection_clob_snapshot_limit=max(0, int(orderbook_limit)),
    )
    gamma = PolymarketGammaClient(run_config.gamma_base_url, timeout=run_config.data_collection_request_timeout_seconds, retry_policy=GammaRetryPolicy(run_config.data_collection_max_retries, run_config.data_collection_retry_backoff_seconds))
    markets, meta = collect_esports_market_universe(
        gamma,
        run_config,
        market_limit=market_limit,
        event_limit=event_limit or market_limit,
        include_sports_metadata=include_sports_metadata,
        include_tags=include_tags,
        include_slug_seeds=include_slug_seeds,
    )
    clob = CLOBReadOnlyClient(run_config.clob_base_url, timeout=run_config.data_collection_request_timeout_seconds, retry_policy=CLOBRetryPolicy(run_config.data_collection_max_retries, run_config.data_collection_retry_backoff_seconds))
    orderbooks, ob_meta = collect_orderbook_snapshots(clob, markets, run_config, limit=orderbook_limit)
    paths_extra = _write_esports_outputs(run_config, markets, orderbooks, meta, ob_meta, market_limit, event_limit or market_limit, orderbook_limit, include_sports_metadata, include_tags, include_slug_seeds)
    metrics = _quality_metrics(markets, orderbooks, meta)
    return {"markets": markets, "orderbooks": orderbooks, "metrics": metrics, "paths": paths_extra, "meta": meta, "orderbook_meta": ob_meta}


def collect_esports_market_universe(
    client: PolymarketGammaClient,
    config: EffectiveConfig,
    *,
    market_limit: int | None = None,
    event_limit: int | None = None,
    include_sports_metadata: bool = False,
    include_tags: bool = False,
    include_slug_seeds: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    market_limit = max(1, int(market_limit or config.data_collection_market_limit))
    event_limit = max(1, int(event_limit or market_limit))
    errors: list[dict[str, str]] = []
    sports_rows: list[dict[str, Any]] = []
    tag_rows: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    standalone_markets: list[dict[str, Any]] = []
    source_params: list[dict[str, Any]] = []

    if include_sports_metadata:
        try:
            sports_rows = client.list_sports()
            for row in sports_rows:
                if _metadata_is_esports(row):
                    source_params.extend(_params_from_metadata(row, "sports_metadata"))
        except Exception as exc:
            errors.append({"stage": "sports_metadata", "type": type(exc).__name__, "message": str(exc)})
    if include_tags:
        try:
            tag_rows = client.list_tags()
            for row in tag_rows:
                if _metadata_is_esports(row):
                    source_params.extend(_params_from_metadata(row, "tags"))
        except Exception as exc:
            errors.append({"stage": "tags", "type": type(exc).__name__, "message": str(exc)})

    # Broad sports tag plus discovered tag/series params. Previous scanner was too
    # dependent on generic sports filtering; this keeps the source graph visible.
    source_params.append({"source": "sports_tag", "tag_id": 1})
    if include_slug_seeds:
        # Use slug seeds as lightweight API hints, not as a Cartesian scan. Some
        # Gamma deployments ignore q/search; fanning out every seed can repeat the
        # same broad result set dozens of times.
        source_params.append({"source": "slug_seed", "q": "esports"})
        source_params.append({"source": "slug_seed", "search": "esports"})
    source_params = _dedupe_params(source_params)[:20]

    seen_events: set[str] = set()
    for params in source_params:
        query = {k: v for k, v in params.items() if k != "source"}
        offset = 0
        max_pages = max(1, (event_limit + 99) // 100) if params.get("source") == "sports_tag" else 1
        pages_seen = 0
        while len(events) < event_limit and pages_seen < max_pages:
            try:
                page = client.list_events(active="true", closed="false", limit=min(100, event_limit), offset=offset, **query)
            except Exception as exc:
                errors.append({"stage": f"events:{params.get('source')}", "type": type(exc).__name__, "message": str(exc)})
                break
            if not page:
                break
            added_this_page = 0
            for event in page:
                key = str(event.get("id") or event.get("slug") or id(event))
                if key in seen_events:
                    continue
                seen_events.add(key)
                event["_discovery_source"] = str(params.get("source") or "events")
                events.append(event)
                added_this_page += 1
                if len(events) >= event_limit:
                    break
            pages_seen += 1
            if len(page) < min(100, event_limit) or added_this_page == 0:
                break
            offset += min(100, event_limit)

    try:
        standalone_markets.extend(client.iter_active_markets(limit=100, max_records=market_limit))
    except Exception as exc:
        errors.append({"stage": "markets_broad", "type": type(exc).__name__, "message": str(exc)})
    # Slug seeds are kept as event API hints above and diagnostics context. Avoid
    # an unbounded per-seed /markets fan-out because Gamma may ignore unknown query
    # params, turning a targeted search into repeated broad scans.

    raw_pairs = flatten_event_markets(events)
    raw_pairs.extend((None, market) for market in standalone_markets)
    normalized: list[dict[str, Any]] = []
    diagnostics_rows: list[dict[str, Any]] = []
    seen_markets: set[str] = set()
    for event, raw_market in raw_pairs[: max(market_limit * 3, market_limit)]:
        market = normalize_market(raw_market, event=event)
        market_key = str(market.get("market_id") or market.get("slug") or id(raw_market))
        if market_key in seen_markets:
            continue
        seen_markets.add(market_key)
        normalized_market = normalize_esports_market(market, event=event)
        diag = _diagnostic_row(normalized_market, event=event)
        diagnostics_rows.append(diag)
        if diag["is_confirmed_esports"]:
            normalized.append(normalized_market)
        if len(normalized) >= market_limit:
            break

    keyword_by_field = _keyword_hits_by_field(diagnostics_rows)
    meta = {
        "downloaded_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "universe_profile": "esports",
        "raw_events_count": len(events),
        "raw_markets_count": len(raw_pairs),
        "standalone_markets_count": len(standalone_markets),
        "sports_metadata_rows": len(sports_rows),
        "sports_metadata_esports_rows": sum(1 for r in sports_rows if _metadata_is_esports(r)),
        "tags_rows": len(tag_rows),
        "tags_esports_rows": sum(1 for r in tag_rows if _metadata_is_esports(r)),
        "source_params": source_params[:200],
        "keyword_hits_by_field": keyword_by_field,
        "diagnostics_rows": diagnostics_rows[:1000],
        "rejected_esports_like_candidates": [r for r in diagnostics_rows if r.get("is_esports_like") and not r.get("is_confirmed_esports")][:100],
        "near_match_examples": [r for r in diagnostics_rows if r.get("keyword_hits") and not r.get("is_confirmed_esports")][:25],
        "normalized_count": len(normalized),
        "filters_applied": {"esports_only": True, "research_only": True, "market_limit": market_limit, "event_limit": event_limit},
        "errors": errors,
        "source_endpoints": ["GET /sports", "GET /tags", "GET /events", "GET /markets"],
    }
    return normalized, meta


def market_is_esports(market: dict[str, Any]) -> bool:
    parsed = parse_esports_market(market)
    return bool(parsed["is_esports"])


def normalize_esports_market(market: dict[str, Any], *, event: dict[str, Any] | None = None) -> dict[str, Any]:
    parsed = parse_esports_market(market, event=event)
    out = dict(market)
    token_ids = out.get("clobTokenIds") or out.get("clob_token_ids") or []
    raw_payload = market.get("raw_json")
    if isinstance(raw_payload, dict) and isinstance(raw_payload.get("event"), dict):
        event_payload = {k: v for k, v in raw_payload["event"].items() if k not in {"markets", "Markets"}}
        raw_payload = {"market": raw_payload.get("market"), "event": event_payload}
    out.update({
        "sport": "esports",
        "sport_raw": market.get("sport", ""),
        "game_title": parsed["game_title"],
        "esport_league": market.get("league") or market.get("competition") or "",
        "tournament": market.get("competition") or market.get("league") or "",
        "team_a": "",
        "team_b": "",
        "market_type": "esports",
        "market_subtype": parsed["market_subtype"],
        "map_number": parsed["map_number"],
        "line": parsed["line"],
        "handicap": parsed["handicap"],
        "pm_line": parsed["line"] or market.get("pm_line") or "",
        "pm_handicap": parsed["handicap"] or market.get("pm_handicap") or "",
        "clob_token_ids": token_ids,
        "clobTokenIds": token_ids,
        "discovery_source": (event or {}).get("_discovery_source") or market.get("discovery_source") or "markets_broad",
        "discovery_confidence": _confidence(parsed, market, event),
        "rejection_reason": parsed.get("rejection_reason", ""),
        "esports_supported_for_matching": subtype_supported(parsed["market_subtype"]),
        "raw_json": raw_payload,
    })
    return out


def load_latest_esports_jsonl(path: str | Path) -> list[dict[str, Any]]:
    file = Path(path)
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_esports_outputs(config: EffectiveConfig, markets: list[dict[str, Any]], orderbooks: list[dict[str, Any]], meta: dict[str, Any], ob_meta: dict[str, Any], market_limit: int, event_limit: int, orderbook_limit: int, include_sports_metadata: bool, include_tags: bool, include_slug_seeds: bool) -> dict[str, Path]:
    data_dir = config.resolved_data_dir()
    stamp = utc_stamp()
    processed = Path(data_dir) / "processed" / "esports"
    reports = esports_reports_dir(data_dir)
    processed.mkdir(parents=True, exist_ok=True)
    market_csv = processed / f"esports_market_universe_{stamp}.csv"
    orderbook_csv = processed / f"esports_orderbooks_{stamp}.csv"
    write_csv(market_csv, markets, MARKET_COLUMNS)
    write_csv(orderbook_csv, orderbooks)
    latest_markets = write_jsonl(processed / "esports_markets_latest.jsonl", markets)
    latest_orderbooks = write_jsonl(processed / "esports_orderbooks_latest.jsonl", orderbooks)

    diagnostics_csv = reports / f"esports_discovery_diagnostics_{stamp}.csv"
    diagnostics_md = reports / f"esports_discovery_diagnostics_{stamp}.md"
    diagnostics_meta = reports / f"esports_discovery_diagnostics_{stamp}.meta.json"
    diag_rows = meta.get("diagnostics_rows") or []
    write_csv(diagnostics_csv, diag_rows)
    diagnostics_md.write_text(_diagnostics_markdown(meta, diag_rows), encoding="utf-8")
    write_json(diagnostics_meta, {"metrics": {k: v for k, v in meta.items() if k != "diagnostics_rows"}, "parameters": {"market_limit": market_limit, "event_limit": event_limit, "include_sports_metadata": include_sports_metadata, "include_tags": include_tags, "include_slug_seeds": include_slug_seeds}})

    metrics = _quality_metrics(markets, orderbooks, meta)
    md = _quality_markdown(metrics, markets, orderbooks)
    paths = write_report_bundle(prefix="esports_market_quality", rows=markets, markdown=md, raw_payload={"market_meta": meta, "orderbook_meta": ob_meta}, config=config, parameters={"market_limit": market_limit, "event_limit": event_limit, "orderbook_limit": orderbook_limit, "include_sports_metadata": include_sports_metadata, "include_tags": include_tags, "include_slug_seeds": include_slug_seeds, "source_endpoints": ["Polymarket public Gamma /sports,/tags,/events,/markets", "Polymarket public CLOB /book"]}, metrics=metrics, processed_latest_name="esports_markets_latest.csv")
    paths.update({"market_universe_csv": market_csv, "orderbooks_csv": orderbook_csv, "latest_markets_jsonl": latest_markets, "latest_orderbooks_jsonl": latest_orderbooks, "diagnostics_csv": diagnostics_csv, "diagnostics_md": diagnostics_md, "diagnostics_meta": diagnostics_meta})
    return paths


def _diagnostic_row(market: dict[str, Any], *, event: dict[str, Any] | None) -> dict[str, Any]:
    fields = {"question": market.get("question"), "slug": market.get("slug"), "description": market.get("description"), "rules": market.get("rules"), "tags": " ".join(map(str, market.get("tags") or [])), "category": market.get("category"), "event_slug": market.get("event_slug")}
    hits = {name: esports_keyword_hits(value) for name, value in fields.items()}
    flat_hits = sorted({term for h in hits.values() for group in ("games", "tournaments") for term in h[group]})
    is_like = bool(flat_hits)
    confirmed = is_esports_text(*fields.values())
    return {"market_id": market.get("market_id"), "event_id": market.get("event_id"), "slug": market.get("slug"), "question": market.get("question"), "discovery_source": market.get("discovery_source"), "game_title": market.get("game_title"), "market_subtype": market.get("market_subtype"), "keyword_hits": ",".join(flat_hits), "keyword_hits_by_field": json.dumps(hits, sort_keys=True), "is_esports_like": is_like, "is_confirmed_esports": confirmed, "rejection_reason": "" if confirmed else "NO_STRONG_ESPORTS_CONTEXT", "raw_json": ""}


def _quality_metrics(markets: list[dict[str, Any]], orderbooks: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    with_ba = [r for r in orderbooks if r.get("best_bid") is not None and r.get("best_ask") is not None]
    executable = [r for r in with_ba if float(r.get("spread") or 999) <= 0.10 and float(r.get("depth_top") or 0) > 0]
    return {"raw_markets_scanned": meta.get("raw_markets_count", 0), "raw_events_scanned": meta.get("raw_events_count", 0), "sports_metadata_rows": meta.get("sports_metadata_rows", 0), "tags_rows": meta.get("tags_rows", 0), "esports_candidates": len(meta.get("diagnostics_rows") or []), "pm_esports_markets": len(markets), "clean_supported_markets": sum(1 for m in markets if m.get("esports_supported_for_matching")), "orderbooks": len(orderbooks), "valid_orderbooks": len(with_ba), "bid_ask": len(with_ba), "no_bid_ask": len(orderbooks) - len(with_ba), "executable_markets": len(executable), "game_counts": dict(Counter(str(m.get("game_title") or "unknown") for m in markets)), "subtype_counts": dict(Counter(str(m.get("market_subtype") or "unknown") for m in markets)), "supported_vs_unsupported": dict(Counter("supported" if m.get("esports_supported_for_matching") else "unsupported" for m in markets))}


def _quality_markdown(metrics: dict[str, Any], markets: list[dict[str, Any]], orderbooks: list[dict[str, Any]]) -> str:
    top = sorted([r for r in orderbooks if r.get("best_bid") is not None and r.get("best_ask") is not None], key=lambda r: float(r.get("depth_top") or 0), reverse=True)[:25]
    return "\n".join(["# Esports market quality (read-only)", *[f"{k}: `{v}`" for k, v in metrics.items()], "", "## Top executable/orderbook markets", markdown_table(top, ["market_id", "outcome", "best_bid", "best_ask", "spread", "depth_top", "question"]), "", "## Markets sample", markdown_table(markets[:50], ["market_id", "question", "game_title", "market_subtype", "map_number", "line", "liquidity", "volume_24h", "discovery_source"]), "", "Safety: public Gamma/CLOB market-data only; no auth, no wallet, no orders."])


def _diagnostics_markdown(meta: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    return "\n".join(["# Esports discovery diagnostics (read-only)", f"raw_events_scanned: `{meta.get('raw_events_count')}`", f"raw_markets_scanned: `{meta.get('raw_markets_count')}`", f"sports_metadata_rows: `{meta.get('sports_metadata_rows')}`", f"tags_rows: `{meta.get('tags_rows')}`", f"confirmed_esports: `{meta.get('normalized_count')}`", f"keyword_hits_by_field: `{meta.get('keyword_hits_by_field')}`", "", "## Near/rejected examples", markdown_table(rows[:50], ["market_id", "question", "game_title", "market_subtype", "keyword_hits", "is_confirmed_esports", "rejection_reason"]), "", "Safety: diagnostics only; public endpoints only."])


def _keyword_hits_by_field(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for row in rows:
        raw = row.get("keyword_hits_by_field")
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            payload = {}
        for field, hits in (payload or {}).items():
            if hits.get("games") or hits.get("tournaments"):
                counts[field] += 1
    return dict(counts)


def _metadata_is_esports(row: dict[str, Any]) -> bool:
    return is_esports_text(*[v for v in row.values() if not isinstance(v, (dict, list))])


def _params_from_metadata(row: dict[str, Any], source: str) -> list[dict[str, Any]]:
    params: list[dict[str, Any]] = []
    for key in ("series", "series_id", "seriesId"):
        if row.get(key):
            params.append({"source": source, "series_id": row.get(key)})
    for key in ("tag_id", "tagId", "id"):
        if row.get(key):
            params.append({"source": source, "tag_id": row.get(key)})
    for tag in str(row.get("tags") or "").split(","):
        if tag.strip() and tag.strip() != "1":
            params.append({"source": source, "tag_id": tag.strip()})
    slug = row.get("slug") or row.get("sport") or row.get("name")
    if slug:
        params.append({"source": source, "q": slug})
    return params


def _dedupe_params(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    for item in params:
        key = tuple(sorted((str(k), str(v)) for k, v in item.items()))
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _confidence(parsed: dict[str, Any], market: dict[str, Any], event: dict[str, Any] | None) -> str:
    if parsed.get("game_title") != "unknown" and subtype_supported(parsed.get("market_subtype", "")):
        return "high"
    if parsed.get("keyword_hits", {}).get("games") or (event or {}).get("_discovery_source") in {"sports_metadata", "tags"}:
        return "medium"
    return "low"


def _counts(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    return dict(Counter(str(row.get(key) or "unknown") for row in rows))
