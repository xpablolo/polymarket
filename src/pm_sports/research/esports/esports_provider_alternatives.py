"""Static esports odds provider alternatives diagnostics. No integrations/calls."""

from __future__ import annotations

from typing import Any

PROVIDER_OPTIONS: list[dict[str, Any]] = [
    {"rank": 1, "provider": "PandaScore", "games_covered": "LoL, CS2/CS:GO, Dota 2, Valorant, Rocket League, CoD and more", "odds_availability": "Possible but plan-dependent; strongest known value is fixtures/entities", "fixtures_team_tournament_metadata": "excellent", "live_data": "yes/plan-dependent", "api_key_trial_known_from_docs_config": "public docs/token auth; no local key configured", "expected_complexity": "medium", "best_use_case": "canonical esports taxonomy + fixtures/team/tournament mapping", "recommended_next_step": "evaluate trial/docs first; only build adapter if odds endpoints cover PM subtypes", "integration_status": "NOT_INTEGRATED_STATIC_REPORT_ONLY"},
    {"rank": 2, "provider": "OddsPapi", "games_covered": "odds-first sports/esports coverage; verify exact games/leagues", "odds_availability": "core product is odds API; must validate esports breadth", "fixtures_team_tournament_metadata": "medium", "live_data": "likely/verify", "api_key_trial_known_from_docs_config": "no local key configured", "expected_complexity": "medium", "best_use_case": "odds-first replacement if The Odds API has no esports keys", "recommended_next_step": "request docs/trial and test h2h/totals/spreads for CS2/LoL/Valorant", "integration_status": "NOT_INTEGRATED_STATIC_REPORT_ONLY"},
    {"rank": 3, "provider": "Abios", "games_covered": "enterprise esports schedules/live data across major titles", "odds_availability": "available in some product tiers/partners; verify commercial access", "fixtures_team_tournament_metadata": "excellent", "live_data": "yes", "api_key_trial_known_from_docs_config": "OAuth/API credentials; no local key configured", "expected_complexity": "high", "best_use_case": "production-grade taxonomy/live fixtures when budget/contracts are acceptable", "recommended_next_step": "commercial evaluation; do not implement before confirming odds scope", "integration_status": "NOT_INTEGRATED_STATIC_REPORT_ONLY"},
    {"rank": 4, "provider": "OpticOdds", "games_covered": "odds-focused provider with esports categories; verify game list", "odds_availability": "odds API focus; validate map props and bookmaker coverage", "fixtures_team_tournament_metadata": "medium", "live_data": "yes/verify", "api_key_trial_known_from_docs_config": "no local key configured", "expected_complexity": "medium", "best_use_case": "bookmaker odds normalization and market breadth", "recommended_next_step": "trial coverage matrix vs PM universe", "integration_status": "NOT_INTEGRATED_STATIC_REPORT_ONLY"},
    {"rank": 5, "provider": "manual_csv_fallback", "games_covered": "whatever PM markets are exported for QA", "odds_availability": "manual operator input only", "fixtures_team_tournament_metadata": "manual", "live_data": "no", "api_key_trial_known_from_docs_config": "not applicable", "expected_complexity": "low", "best_use_case": "short-term QA when PM has markets but provider has zero coverage", "recommended_next_step": "generate template; fill only supported subtypes; no fair value without manual odds", "integration_status": "LOCAL_ONLY_NOT_PROVIDER_INTEGRATION"},
]


def provider_options_rows() -> list[dict[str, Any]]:
    return [dict(row) for row in PROVIDER_OPTIONS]


def provider_options_markdown(rows: list[dict[str, Any]]) -> str:
    lines = ["# Esports provider alternatives (static diagnostic)", "", "No real calls/integrations were made.", ""]
    for row in rows:
        lines.extend([
            f"## {row['rank']}. {row['provider']}",
            f"- games_covered: {row['games_covered']}",
            f"- odds_availability: {row['odds_availability']}",
            f"- fixtures/team/tournament metadata: {row['fixtures_team_tournament_metadata']}",
            f"- live_data: {row['live_data']}",
            f"- API key/trial known from docs/config: {row['api_key_trial_known_from_docs_config']}",
            f"- expected_complexity: {row['expected_complexity']}",
            f"- best_use_case: {row['best_use_case']}",
            f"- recommended_next_step: {row['recommended_next_step']}",
            "",
        ])
    lines.append("Safety: static report only; no API keys, no provider auth, no Polymarket auth, no orders, no broker.")
    return "\n".join(lines)
