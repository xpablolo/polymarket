"""Market discovery, normalization, filtering, and storage for real read-only data."""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pm_sports.clients.polymarket_gamma import PolymarketGammaClient
from pm_sports.config import EffectiveConfig
from pm_sports.data.artifact_metadata import write_artifact_metadata
from pm_sports.data.football_market_parsing import parse_football_market_terms
from pm_sports.schemas import Market

NO_FOOTBALL_MARKETS_MESSAGE = "no football markets found under current query/config"
UNIVERSE_PROFILES = {"sports_all", "football_only", "high_liquidity_sports", "candidate_research"}
_FOOTBALL_TERMS = {
    "football",
    "soccer",
    "premier league",
    "la liga",
    "serie a",
    "bundesliga",
    "ligue 1",
    "champions league",
    "club world cup",
    "europa league",
    "world cup",
    "copa",
    "euro",
    "mls",
    "uefa",
    "fifa",
}
_FOOTBALL_CONTEXT_TERMS = _FOOTBALL_TERMS | {"sports", "sport"}
_KNOWN_FOOTBALL_TEAMS = {
    "arsenal",
    "chelsea",
    "liverpool",
    "manchester city",
    "man city",
    "manchester united",
    "man united",
    "tottenham",
    "barcelona",
    "real madrid",
    "atletico madrid",
    "bayern munich",
    "borussia dortmund",
    "psg",
    "paris saint germain",
    "inter",
    "inter milan",
    "internazionale",
    "ac milan",
    "juventus",
    "napoli",
    "roma",
    "benfica",
    "porto",
    "ajax",
    "boca juniors",
    "river plate",
    "argentina",
    "brazil",
    "france",
    "spain",
    "england",
    "germany",
    "italy",
    "portugal",
    "netherlands",
    "usa",
    "mexico",
    "uruguay",
}
_SPORT_TERMS = {
    "football": _FOOTBALL_TERMS,
    "basketball": {"nba", "wnba", "basketball", "euroleague"},
    "baseball": {"mlb", "baseball"},
    "american_football": {"nfl", "college football", "ncaa football"},
    "hockey": {"nhl", "hockey"},
    "tennis": {"tennis", "atp", "wta"},
    "mma": {"ufc", "mma"},
    "golf": {"golf", "pga"},
}
_MARKET_TYPES = {
    "match_winner",
    "draw",
    "double_chance",
    "to_advance",
    "group_winner",
    "tournament_winner",
    "next_goal",
    "both_teams_to_score",
    "over_under",
    "clean_sheet",
    "player_market",
    "top_goalscorer",
    "correct_score",
    "spread",
    "handicap",
    "unknown",
}


def collect_market_universe(client: PolymarketGammaClient, config: EffectiveConfig) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch active Gamma events, flatten markets, normalize and filter them."""
    errors: list[dict[str, str]] = []
    raw_events: list[dict[str, Any]] = []
    raw_markets: list[dict[str, Any]] = []
    try:
        if config.data_collection_sports_only:
            raw_events = discover_sports_events(client, config)
        else:
            raw_events = client.iter_active_events(limit=100, max_records=config.data_collection_market_limit)
    except Exception as exc:  # surfaced in report instead of exploding obscurely
        errors.append({"type": type(exc).__name__, "message": str(exc), "stage": "events"})
        try:
            raw_events = client.iter_active_events(limit=100, max_records=config.data_collection_market_limit)
        except Exception as fallback_exc:
            errors.append({"type": type(fallback_exc).__name__, "message": str(fallback_exc), "stage": "events_fallback"})

    flattened = flatten_event_markets(raw_events)
    if not flattened:
        try:
            raw_markets = client.iter_active_markets(limit=100, max_records=config.data_collection_market_limit)
            flattened = [(None, market) for market in raw_markets]
        except Exception as exc:
            errors.append({"type": type(exc).__name__, "message": str(exc), "stage": "markets_fallback"})

    normalized: list[dict[str, Any]] = []
    parsing_issues: list[str] = []
    for event, raw_market in flattened[: config.data_collection_market_limit]:
        market = normalize_market(raw_market, event=event)
        parsing_issues.extend(market.pop("_parsing_issues", []))
        if not _passes_filters(market, config):
            continue
        normalized.append(market)

    meta = {
        "downloaded_at": utc_iso(),
        "universe_profile": universe_profile_from_config(config),
        "filters_applied": filters_applied_from_config(config),
        "raw_events_count": len(raw_events),
        "raw_markets_count": len(flattened) if flattened else len(raw_markets),
        "normalized_count": len(normalized),
        "parsing_issues": parsing_issues,
        "notices": [NO_FOOTBALL_MARKETS_MESSAGE] if config.data_collection_football_only and not normalized else [],
        "errors": errors,
        "effective_config": config.to_dict(),
        "config_hash": config.config_hash,
        "source_endpoints": ["GET /sports", "GET /events", "GET /markets"],
    }
    return normalized, meta


def discover_sports_events(client: PolymarketGammaClient, config: EffectiveConfig) -> list[dict[str, Any]]:
    """Fetch sports-scoped events using public Gamma sports/tag metadata when available."""
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    page_size = min(100, max(1, config.data_collection_market_limit))

    params_list: list[dict[str, Any]] = []
    if config.data_collection_football_only:
        for sport in client.list_sports():
            if not _sports_record_is_football(sport):
                continue
            series_id = sport.get("series")
            if series_id:
                params_list.append({"series_id": series_id})
            for tag_id in str(sport.get("tags") or "").split(","):
                if tag_id.strip() and tag_id.strip() != "1":
                    params_list.append({"tag_id": tag_id.strip()})
    else:
        # Polymarket's public /sports records consistently include tag_id=1 for
        # sports. Querying it avoids scanning unrelated political/crypto events.
        params_list.append({"tag_id": 1})

    if not params_list:
        params_list.append({"tag_id": 1})

    for params in params_list:
        offset = 0
        while len(events) < config.data_collection_market_limit:
            page = client.list_events(active="true", closed="false", limit=page_size, offset=offset, **params)
            if not page:
                break
            for event in page:
                event_key = str(event.get("id") or event.get("slug") or id(event))
                if event_key in seen:
                    continue
                seen.add(event_key)
                events.append(event)
                if len(events) >= config.data_collection_market_limit:
                    break
            if len(page) < page_size:
                break
            offset += page_size
    return events


def universe_profile_from_config(config: EffectiveConfig) -> str:
    """Return the reproducible universe profile name implied by config/overrides."""
    configured = str(getattr(config, "data_collection_universe_profile", "") or "").strip()
    if configured in UNIVERSE_PROFILES:
        profile = configured
    elif config.data_collection_football_only:
        profile = "football_only"
    elif config.data_collection_min_liquidity > 0 or config.data_collection_min_volume_24h > 0:
        profile = "high_liquidity_sports"
    else:
        profile = "sports_all"
    if config.data_collection_football_only:
        return "football_only"
    return profile


def filters_applied_from_config(config: EffectiveConfig) -> dict[str, Any]:
    return {
        "sports_only": config.data_collection_sports_only,
        "football_only": config.data_collection_football_only,
        "min_liquidity": config.data_collection_min_liquidity,
        "min_volume_24h": config.data_collection_min_volume_24h,
        "require_enable_order_book": config.data_collection_require_enable_order_book,
        "market_limit": config.data_collection_market_limit,
        "clob_snapshot_limit": config.data_collection_clob_snapshot_limit,
    }


def profile_processed_dir(data_dir: str | Path, collection: str, universe_profile: str | None) -> Path:
    """Profile-aware processed directory, keeping sports_all backwards-compatible at root."""
    base = Path(data_dir) / "processed" / collection
    profile = universe_profile or "sports_all"
    return base if profile == "sports_all" else base / profile


def profile_raw_dir(data_dir: str | Path, collection: str, universe_profile: str | None) -> Path:
    base = Path(data_dir) / "raw" / collection
    profile = universe_profile or "sports_all"
    return base if profile == "sports_all" else base / profile


def profile_reports_dir(data_dir: str | Path, universe_profile: str | None) -> Path:
    base = Path(data_dir) / "reports"
    profile = universe_profile or "sports_all"
    return base if profile == "sports_all" else base / profile


def _sports_record_is_football(record: dict[str, Any]) -> bool:
    code = str(record.get("sport") or "").lower()
    tags = {part.strip() for part in str(record.get("tags") or "").split(",") if part.strip()}
    football_codes = {
        "epl", "lal", "bun", "fl1", "sea", "ucl", "uel", "mls", "acn",
        "afc", "ofc", "fif", "ere", "arg", "itc", "mex", "lcs", "lib",
        "sud", "tur", "con", "cof", "uef", "caf", "rus", "efa", "efl",
        "cdr",
    }
    return code in football_codes or "100350" in tags


def flatten_event_markets(events: Iterable[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    flattened: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for event in events:
        for key in ("markets", "Markets"):
            markets = event.get(key)
            if isinstance(markets, list):
                flattened.extend((event, market) for market in markets if isinstance(market, dict))
                break
    return flattened


def normalize_market(raw: dict[str, Any], *, event: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalize a Gamma market with conservative defaults for missing fields."""
    event = event or {}
    issues: list[str] = []
    token_ids, token_issues = parse_clob_token_ids(raw.get("clobTokenIds") or raw.get("tokenIds") or raw.get("clob_token_ids"))
    issues.extend(token_issues)
    outcomes, outcome_issues = parse_json_list(raw.get("outcomes"), field="outcomes")
    prices, price_issues = parse_json_list(raw.get("outcomePrices") or raw.get("outcome_prices"), field="outcomePrices")
    issues.extend(outcome_issues)
    issues.extend(price_issues)

    tags = extract_tags(raw, event)
    question = as_str(raw.get("question") or raw.get("title") or raw.get("name"))
    slug = as_str(raw.get("slug") or raw.get("marketSlug"))
    description = as_str(raw.get("description") or raw.get("rules") or raw.get("resolutionCriteria"))
    event_id = as_str(event.get("id") or event.get("eventId") or raw.get("eventId") or raw.get("event_id"))
    event_slug = as_str(event.get("slug") or raw.get("eventSlug") or raw.get("event_slug"))
    metadata_text = " ".join(
        item
        for item in [
            question,
            slug,
            description,
            event_slug,
            as_str(event.get("title") or event.get("name")),
            as_str(raw.get("category") or event.get("category")),
            " ".join(tags),
        ]
        if item
    )
    sport = infer_sport(raw, event=event, tags=tags, metadata_text=metadata_text)
    market_type, market_type_confidence = infer_market_type_with_confidence(raw, question=question, slug=slug, outcomes=outcomes, metadata_text=metadata_text)
    parsed_terms = parse_football_market_terms(raw, question=question, slug=slug, description=description, rules=as_str(raw.get("rules")), market_type=market_type)

    normalized = {
        "market_id": as_str(raw.get("id") or raw.get("marketId") or raw.get("conditionId") or raw.get("condition_id")),
        "event_id": event_id,
        "slug": slug,
        "event_slug": event_slug,
        "question": question,
        "description": description,
        "rules": as_str(raw.get("rules")),
        "sport": sport,
        "league": infer_league(raw, event=event, tags=tags, metadata_text=metadata_text),
        "competition": as_str(raw.get("competition") or event.get("competition") or event.get("seriesSlug") or event.get("series")),
        "category": as_str(raw.get("category") or event.get("category")),
        "tags": tags,
        "market_type": market_type,
        "market_type_confidence": market_type_confidence,
        "pm_line": parsed_terms["pm_line"],
        "pm_handicap": parsed_terms["pm_handicap"],
        "pm_score_home": parsed_terms["pm_score_home"],
        "pm_score_away": parsed_terms["pm_score_away"],
        "pm_side": parsed_terms["pm_side"],
        "outcomes": outcomes,
        "outcomePrices": prices,
        "clobTokenIds": token_ids,
        "condition_id": as_str(raw.get("conditionId") or raw.get("condition_id")),
        "start_time": first_present(raw, event, ("startTime", "start_time", "gameStartTime", "startDate", "startDateIso")),
        "end_time": first_present(raw, event, ("endDate", "endTime", "end_time", "closeTime")),
        "liquidity": as_float(raw.get("liquidity") or raw.get("liquidityNum") or raw.get("liquidity_num"), default=0.0),
        "volume_24h": as_float(raw.get("volume24hr") or raw.get("volume24h") or raw.get("volume_24h"), default=0.0),
        "active": as_bool(raw.get("active"), default=True),
        "closed": as_bool(raw.get("closed"), default=False),
        "enable_order_book": as_bool(raw.get("enableOrderBook") or raw.get("enable_order_book"), default=False),
        "resolution_source": as_str(raw.get("resolutionSource") or raw.get("resolution_source")),
        "raw_json": {"market": raw, "event": event} if event else raw,
        "_parsing_issues": issues,
    }
    return normalized


def parse_clob_token_ids(value: Any) -> tuple[list[str], list[str]]:
    values, issues = parse_json_list(value, field="clobTokenIds")
    token_ids = [str(item).strip() for item in values if str(item).strip()]
    return list(dict.fromkeys(token_ids)), issues


def parse_json_list(value: Any, *, field: str) -> tuple[list[Any], list[str]]:
    if value is None or value == "":
        return [], []
    if isinstance(value, list):
        return value, []
    if isinstance(value, tuple):
        return list(value), []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return [], []
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            if "," in stripped:
                return [part.strip() for part in stripped.split(",") if part.strip()], [f"{field}:comma_string"]
            return [stripped], [f"{field}:plain_string"]
        if isinstance(parsed, list):
            return parsed, []
        return [parsed], [f"{field}:json_non_list"]
    return [value], [f"{field}:unexpected_{type(value).__name__}"]


def infer_sport(raw: dict[str, Any] | None = None, *, event: dict[str, Any] | None = None, tags: list[str] | None = None, metadata_text: str = "") -> str:
    raw = raw or {}
    event = event or {}
    explicit = as_str(raw.get("sport") or raw.get("sportName") or event.get("sport") or event.get("sportName")).lower()
    if explicit:
        return _normalize_sport(explicit)
    haystack = normalize_search_text(f"{metadata_text} {' '.join(tags or [])} {raw.get('category', '')} {event.get('category', '')}")
    sports_context = _has_sports_context(raw, event, tags, haystack)

    # Football is intentionally stricter than the generic sports taxonomy:
    # known team names alone are not enough unless the surrounding metadata is
    # already sports/football scoped. This avoids politics/celebrity/event-title
    # false positives while still recognizing real football markets.
    if sports_context and any(_contains_term(haystack, term) for term in _FOOTBALL_TERMS | _KNOWN_FOOTBALL_TEAMS):
        return "football"

    for sport, terms in _SPORT_TERMS.items():
        if sport == "football":
            continue
        if any(_contains_term(haystack, term) for term in terms):
            return sport
    return "unknown"


def infer_market_type(raw: dict[str, Any] | None = None, *, question: str = "", slug: str = "", outcomes: list[Any] | None = None, metadata_text: str = "") -> str:
    market_type, _confidence = infer_market_type_with_confidence(raw, question=question, slug=slug, outcomes=outcomes, metadata_text=metadata_text)
    return market_type


def infer_market_type_with_confidence(raw: dict[str, Any] | None = None, *, question: str = "", slug: str = "", outcomes: list[Any] | None = None, metadata_text: str = "") -> tuple[str, str]:
    raw = raw or {}
    explicit = as_str(raw.get("marketType") or raw.get("market_type") or raw.get("type")).lower()
    if explicit:
        normalized = explicit.replace("-", "_").replace(" ", "_")
        aliases = {"moneyline": "match_winner", "1x2": "match_winner", "three_way": "match_winner"}
        normalized = aliases.get(normalized, normalized)
        if normalized in _MARKET_TYPES - {"unknown"}:
            return normalized, "high"

    text = normalize_search_text(f"{question} {slug} {metadata_text} {' '.join(str(item) for item in outcomes or [])}")
    outcome_texts = [normalize_search_text(str(item)) for item in outcomes or []]
    outcome_set = set(outcome_texts)

    if _has_any_phrase(text, ("correct score", "exact score", "scoreline")):
        return "correct_score", "high"
    if _has_any_phrase(text, ("spread:", " spread ", "handicap:", " handicap ")) or re.search(r"\([+-]\d+(?:\.\d+)?\)", text):
        return "handicap" if "handicap" in text else "spread", "high"
    if _has_any_phrase(text, ("top goalscorer", "top goal scorer", "golden boot")):
        return "top_goalscorer", "high"
    if _has_any_phrase(text, ("both teams to score", "btts")):
        return "both_teams_to_score", "high"
    if _has_any_phrase(text, ("clean sheet", "shutout")):
        return "clean_sheet", "high"
    if _has_any_phrase(text, ("double chance", "win or draw", "draw or win")):
        return "double_chance", "high"
    if _has_any_phrase(text, ("to advance", "advance to", "to qualify", "qualify for", "qualification")):
        return "to_advance", "high"
    if _has_any_phrase(text, ("next goal", "score next", "next team to score", "next goalscorer", "next goal scorer")):
        return "next_goal", "high"
    if _has_any_phrase(text, ("over ", " under ", "total goals", "goal total", "points total", "runs total")) or re.search(r"(?<![a-z0-9])o/u(?![a-z0-9])", text):
        return "over_under", "high" if ("over" in outcome_set or "under" in outcome_set or re.search(r"\d+(?:\.\d+)?", text)) else "medium"
    if _has_any_phrase(text, ("group winner", "win group", "win the group", "top group", "finish first in group")):
        return "group_winner", "high"
    if _has_any_phrase(text, ("win the tournament", "tournament winner", "win the world cup", "world cup winner", "win the champions league", "champions league winner", "win the league", "league winner", "win the cup", "cup winner", "champion")):
        return "tournament_winner", "high"
    if _has_any_phrase(text, ("end in a draw", "finish in a draw", "match be a draw", "game be a draw")) or "draw" in outcome_set:
        return "draw", "high" if "draw" in outcome_set else "medium"
    if _has_any_phrase(text, ("player", "goalscorer", "goal scorer", "to score", "score a goal", "assist")):
        return "player_market", "medium"
    if re.search(r"(?<![a-z0-9])will\s+[a-z0-9][a-z0-9 &+-]{1,80}\s+score(?![a-z0-9])", text):
        return "player_market", "medium"
    if _has_any_phrase(text, ("match winner", "moneyline", "will beat", "to beat", "vs", " v ")):
        return "match_winner", "high" if _has_any_phrase(text, ("match winner", "moneyline", "will beat", "to beat", "vs")) else "medium"
    if outcomes and outcome_set >= {"yes", "no"} and _has_any_phrase(text, ("will ", " vs ", " v ")):
        return "match_winner", "low"
    return "unknown", "low"


def infer_league(raw: dict[str, Any], *, event: dict[str, Any], tags: list[str], metadata_text: str) -> str:
    explicit = as_str(raw.get("league") or raw.get("leagueName") or event.get("league") or event.get("leagueName"))
    if explicit:
        return explicit
    lower = metadata_text.lower()
    for term in sorted(_FOOTBALL_TERMS, key=len, reverse=True):
        if _contains_term(lower, term) and term not in {"football", "soccer"}:
            return term
    for tag in tags:
        if tag.lower() not in _SPORT_TERMS and tag.lower() not in {"sports", "football", "soccer"}:
            return tag
    return "unknown"


def extract_tags(raw: dict[str, Any], event: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    for source in (raw, event):
        for key in ("tags", "Tags"):
            value = source.get(key)
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        label = item.get("label") or item.get("name") or item.get("slug")
                    else:
                        label = item
                    if label is not None:
                        tags.append(str(label))
        for key in ("tag", "category", "subcategory", "series", "seriesSlug"):
            value = source.get(key)
            if value:
                tags.append(str(value))
    return list(dict.fromkeys(tag.strip() for tag in tags if tag and tag.strip()))


def save_market_universe(markets: list[dict[str, Any]], meta: dict[str, Any], data_dir: str | Path) -> dict[str, Path]:
    data_dir = Path(data_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    universe_profile = str(meta.get("universe_profile") or "sports_all")
    raw_dir = profile_raw_dir(data_dir, "markets", universe_profile)
    processed_dir = profile_processed_dir(data_dir, "market_universe", universe_profile)
    reports_dir = profile_reports_dir(data_dir, universe_profile)
    for directory in (raw_dir, processed_dir, reports_dir):
        directory.mkdir(parents=True, exist_ok=True)

    prefix = "market_universe" if universe_profile == "sports_all" else f"market_universe_{universe_profile}"
    raw_jsonl = raw_dir / f"markets_{stamp}.jsonl"
    processed_jsonl = processed_dir / f"{prefix}_{stamp}.jsonl"
    processed_csv = processed_dir / f"{prefix}_{stamp}.csv"
    latest_jsonl = processed_dir / "latest.jsonl"
    meta_path = reports_dir / f"market_collection_{stamp}.json"

    raw_records = [market.get("raw_json", {}) for market in markets]
    write_jsonl(raw_jsonl, raw_records)
    write_jsonl(processed_jsonl, markets)
    write_jsonl(latest_jsonl, markets)
    write_csv(processed_csv, markets)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True, default=str), encoding="utf-8")
    sidecars = {
        "raw_jsonl_meta": write_artifact_metadata(raw_jsonl, row_count=len(raw_records), run_meta=meta),
        "processed_jsonl_meta": write_artifact_metadata(processed_jsonl, row_count=len(markets), run_meta=meta),
        "processed_csv_meta": write_artifact_metadata(processed_csv, row_count=len(markets), run_meta=meta),
        "latest_jsonl_meta": write_artifact_metadata(latest_jsonl, row_count=len(markets), run_meta=meta),
    }
    return {"raw_jsonl": raw_jsonl, "processed_jsonl": processed_jsonl, "processed_csv": processed_csv, "latest_jsonl": latest_jsonl, "meta": meta_path, **sidecars}


def load_latest_market_universe(data_dir: str | Path, universe_profile: str | None = None) -> list[dict[str, Any]]:
    profile = universe_profile or "sports_all"
    paths = [profile_processed_dir(data_dir, "market_universe", profile) / "latest.jsonl"]
    if profile != "sports_all":
        # Compatibility fallback for pre-profile artifacts. The returned rows are
        # still filtered below so a football-only caller never receives unrelated
        # sports from an old root latest file.
        paths.append(profile_processed_dir(data_dir, "market_universe", "sports_all") / "latest.jsonl")
    for path in paths:
        if path.exists():
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if profile == "football_only":
                records = [record for record in records if record.get("sport") == "football"]
            return records
    return []


def market_collection_summary(markets: list[dict[str, Any]], meta: dict[str, Any], paths: dict[str, Path]) -> str:
    sports_count = sum(1 for market in markets if market.get("sport") != "unknown")
    football_count = sum(1 for market in markets if market.get("sport") == "football")
    enabled_count = sum(1 for market in markets if market.get("enable_order_book"))
    token_count = sum(1 for market in markets if market.get("clobTokenIds"))
    type_counts = Counter(str(market.get("market_type", "unknown")) for market in markets)
    return "\n".join(
        [
            "# Market collection",
            "",
            f"config_hash: `{meta.get('config_hash')}`",
            f"universe_profile: `{meta.get('universe_profile', 'sports_all')}`",
            f"downloaded_at: `{meta.get('downloaded_at')}`",
            f"raw_markets_seen: {meta.get('raw_markets_count', 0)}",
            f"markets_saved: {len(markets)}",
            f"sports_markets: {sports_count}",
            f"football_markets: {football_count}",
            f"enable_order_book_true: {enabled_count}",
            f"markets_with_valid_clobTokenIds: {token_count}",
            *([f"notice: {NO_FOOTBALL_MARKETS_MESSAGE}"] if meta.get("universe_profile") == "football_only" and football_count == 0 else []),
            "",
            "## Market type distribution",
            *[f"- {name}: {count}" for name, count in type_counts.most_common()],
            "",
            "## Paths",
            *[f"- {name}: `{path}`" for name, path in paths.items()],
            "",
            "## Errors",
            *([f"- {err.get('stage')}: {err.get('type')} {err.get('message')}" for err in meta.get("errors", [])] or ["- none"]),
        ]
    )


def clob_tradeable_markets(markets: Iterable[Market]) -> list[Market]:
    """Return markets that expose public CLOB market-data orderbooks."""
    return [market for market in markets if market.is_clob_tradeable_market_data]


def filter_sports_markets(markets: Iterable[Market], *, sports: set[str] | None = None, leagues: set[str] | None = None) -> list[Market]:
    """Filter legacy Market objects by optional sport/league allowlists."""
    result: list[Market] = []
    for market in markets:
        if sports and market.sport not in sports:
            continue
        if leagues and market.league not in leagues:
            continue
        result.append(market)
    return result


def _passes_filters(market: dict[str, Any], config: EffectiveConfig) -> bool:
    if config.data_collection_sports_only and market.get("sport") == "unknown":
        return False
    if config.data_collection_football_only and market.get("sport") != "football":
        return False
    if config.data_collection_require_enable_order_book and not market.get("enable_order_book"):
        return False
    if float(market.get("liquidity") or 0.0) < config.data_collection_min_liquidity:
        return False
    if float(market.get("volume_24h") or 0.0) < config.data_collection_min_volume_24h:
        return False
    return True


def _normalize_sport(value: str) -> str:
    lower = normalize_search_text(value)
    if lower in {"soccer", "football"}:
        return "football"
    if lower in {"nfl", "american football"}:
        return "american_football"
    for sport, terms in _SPORT_TERMS.items():
        if lower == sport or lower in terms:
            return sport
    return lower or "unknown"


def normalize_search_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value))
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    ascii_text = re.sub(r"[’'`]", "", ascii_text.lower())
    ascii_text = re.sub(r"[^a-z0-9./&+ -]+", " ", ascii_text)
    ascii_text = ascii_text.replace("f.c.", "fc").replace("f c", "fc")
    return re.sub(r"\s+", " ", ascii_text).strip()


def _has_sports_context(raw: dict[str, Any], event: dict[str, Any], tags: list[str] | None, haystack: str) -> bool:
    explicit_context = " ".join(
        normalize_search_text(value)
        for value in [
            raw.get("category"),
            event.get("category"),
            raw.get("subcategory"),
            event.get("subcategory"),
            raw.get("series"),
            event.get("series"),
            raw.get("seriesSlug"),
            event.get("seriesSlug"),
            " ".join(tags or []),
        ]
        if value
    )
    if any(_contains_term(explicit_context, term) for term in _FOOTBALL_CONTEXT_TERMS):
        return True
    if any(_contains_term(explicit_context, term) for terms in _SPORT_TERMS.values() for term in terms):
        return True
    # Football governing-body / league names are already sports-scoped enough,
    # but bare team names are not.
    return any(_contains_term(haystack, term) for term in _FOOTBALL_TERMS)


def _has_any_phrase(text: str, phrases: tuple[str, ...]) -> bool:
    return any(_contains_term(text, phrase.strip()) for phrase in phrases if phrase.strip())


def _contains_term(text: str, term: str) -> bool:
    """Match sport taxonomy terms conservatively on word boundaries."""
    escaped = re.escape(normalize_search_text(term))
    # Digits/letters around short terms like MMA/NFL caused false positives in
    # words such as "Emmanuel" and "conflict". Boundaries avoid that noise.
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", normalize_search_text(text)) is not None


def write_jsonl(path: Path, records: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    rows = [flatten_for_csv(record) for record in records]
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = sorted({key for row in rows for key in row})
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def flatten_for_csv(record: dict[str, Any]) -> dict[str, Any]:
    skip = {"raw_json"}
    flattened: dict[str, Any] = {}
    for key, value in record.items():
        if key in skip or key.startswith("_"):
            continue
        if isinstance(value, (list, dict)):
            flattened[key] = json.dumps(value, sort_keys=True, default=str)
        else:
            flattened[key] = value
    return flattened


def first_present(raw: dict[str, Any], event: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = raw.get(key)
        if value is None:
            value = event.get(key)
        if value not in (None, ""):
            return as_str(value)
    return ""


def as_str(value: Any) -> str:
    return "" if value is None else str(value)


def as_float(value: Any, *, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def as_bool(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


__all__ = [
    "clob_tradeable_markets",
    "collect_market_universe",
    "filter_sports_markets",
    "discover_sports_events",
    "flatten_event_markets",
    "filters_applied_from_config",
    "infer_market_type_with_confidence",
    "infer_market_type",
    "infer_sport",
    "load_latest_market_universe",
    "market_collection_summary",
    "NO_FOOTBALL_MARKETS_MESSAGE",
    "normalize_market",
    "profile_processed_dir",
    "profile_raw_dir",
    "profile_reports_dir",
    "parse_clob_token_ids",
    "save_market_universe",
    "universe_profile_from_config",
]
