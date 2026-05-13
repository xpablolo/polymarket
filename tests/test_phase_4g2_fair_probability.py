from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from pm_sports.config import load_effective_config
from pm_sports.research.fair_probability import COMPLEMENT_DERIVED_FROM_GROUP, DIRECT_OUTCOME_FOUND, UNSUPPORTED_MARKET_TYPE, resolve_fair_probability
from pm_sports.research.lifecycle_token_selection import paper_preview_details, select_lifecycle_tokens
from pm_sports.research import provider_real_lifecycle as prl


def _config(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path, max_spread=0.10)


def _h2h_rows():
    return [
        {"outcome": "Arsenal", "decimal_odds": 2.0, "bookmaker": "Pinnacle", "market_type": "match_winner"},
        {"outcome": "Fulham", "decimal_odds": 4.0, "bookmaker": "Pinnacle", "market_type": "match_winner"},
        {"outcome": "Draw", "decimal_odds": 4.0, "bookmaker": "Pinnacle", "market_type": "match_winner"},
    ]


def test_resolver_direct_and_complement_no_team_substitution():
    market = {"question": "Will Arsenal FC win on 2026-05-02?", "market_type": "match_winner"}
    yes = resolve_fair_probability(market=market, snapshot={"outcome": "Yes"}, external_rows=_h2h_rows())
    no = resolve_fair_probability(market=market, snapshot={"outcome": "No"}, external_rows=_h2h_rows())
    assert yes.fair_prob_derivation_status == DIRECT_OUTCOME_FOUND
    assert yes.direct_external_outcome == "Arsenal"
    assert no.fair_prob_derivation_status == COMPLEMENT_DERIVED_FROM_GROUP
    assert no.complement_base_outcome == "Arsenal"
    fulham_direct = resolve_fair_probability(market={"question": "Will Fulham FC win?", "market_type": "match_winner"}, snapshot={"outcome": "Yes"}, external_rows=_h2h_rows())
    assert no.fair_prob != fulham_direct.fair_prob


def test_resolver_draw_and_over_under_exact_line():
    draw = resolve_fair_probability(market={"question": "Will Arsenal vs Fulham end in a draw?", "market_type": "draw"}, snapshot={"outcome": "Yes"}, external_rows=_h2h_rows())
    assert draw.direct_external_outcome == "Draw"
    ou_rows = [
        {"outcome": "Over", "decimal_odds": 1.8, "market_type": "over_under", "line": "2.5"},
        {"outcome": "Under", "decimal_odds": 2.0, "market_type": "over_under", "line": "2.5"},
    ]
    over = resolve_fair_probability(market={"question": "Leeds O/U Over 2.5", "market_type": "over_under"}, snapshot={"outcome": "Yes"}, external_rows=ou_rows)
    assert over.direct_external_outcome == "Over"
    mismatch = resolve_fair_probability(market={"question": "Leeds O/U Over 3.5", "market_type": "over_under"}, snapshot={"outcome": "Yes"}, external_rows=ou_rows)
    assert mismatch.fair_prob is None


def test_resolver_unsupported():
    result = resolve_fair_probability(market={"question": "Correct score?", "market_type": "correct_score"}, snapshot={"outcome": "Yes"}, external_rows=[{"outcome": "1-0", "decimal_odds": 5, "market_type": "correct_score"}])
    assert result.fair_prob_missing_reason == UNSUPPORTED_MARKET_TYPE


def test_lifecycle_high_confidence_sources_and_preview_fee(tmp_path: Path):
    cfg = _config(tmp_path)
    fair_rows = [
        {"token_id": "fair", "match_decision": "MATCH_HIGH_CONFIDENCE", "implied_prob_devigged": "0.47", "eligible_for_paper": "False"},
        {"token_id": "book", "match_decision": "MATCH_HIGH_CONFIDENCE", "eligible_for_paper": "False"},
    ]
    books = [{"token_id": "fair", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100}, {"token_id": "book", "best_bid": 0.4, "best_ask": 0.42, "spread": 0.02, "depth_top": 100}]
    result = select_lifecycle_tokens(fair_value_rows=fair_rows, orderbooks=books, config=cfg, data_dir=str(tmp_path), max_tokens=5, include_research_candidates=False, track_high_confidence=True, fallback_executable=False)
    by_token = {row["token_id"]: row for row in result["tokens"]}
    assert by_token["fair"]["selection_source"] == "HIGH_CONFIDENCE_FAIR_VALUE_TRACKING"
    assert by_token["fair"]["lifecycle_mode"] == "FAIR_VALUE_TRACKING"
    assert by_token["book"]["selection_source"] == "HIGH_CONFIDENCE_BOOK_HEALTH"
    assert by_token["book"]["lifecycle_mode"] == "BOOK_HEALTH_ONLY"
    assert paper_preview_details({"implied_prob_devigged": "0.47"}, best_bid=0.4, best_ask=0.42, spread=0.02, depth=100, no_action=False, config=cfg)["paper_preview_action"] == "WOULD_OPEN_BUY"
    assert paper_preview_details({"implied_prob_devigged": "0.43"}, best_bid=0.4, best_ask=0.42, spread=0.02, depth=100, no_action=False, config=cfg)["paper_preview_reason"] == "NET_EDGE_TOO_SMALL_AFTER_FEE"


def test_latest_aliases_and_metadata_no_secrets(tmp_path: Path):
    cfg = _config(tmp_path)
    rows = [{"token_id": "t", "paper_preview_action": "WOULD_NOT_TRADE", "paper_preview_reason": "BOOK_HEALTH_ONLY", "lifecycle_mode": "BOOK_HEALTH_ONLY"}]
    paths = prl.save_paper_readiness_preview(rows, {"provider_rows": 1}, cfg, tmp_path, parameters={"provider": "the_odds_api", "sport_key": "soccer_epl", "api_key": "bad", "Authorization": "bearer bad"})
    assert paths["latest_csv"].exists()
    assert paths["latest_markdown"].exists()
    assert paths["latest_meta_json"].exists()
    meta = json.loads(Path(paths["latest_meta_json"]).read_text(encoding="utf-8"))
    serialized_parameters = json.dumps(meta.get("parameters", {})).lower()
    assert "api_key" not in serialized_parameters
    assert "authorization" not in serialized_parameters
    assert "bearer" not in serialized_parameters
    assert "secret" not in serialized_parameters
    assert "bad" not in serialized_parameters


def test_no_forbidden_imports_or_calls_4g2():
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "private_key"]
    combined = "\n".join(Path(path).read_text(encoding="utf-8") for path in ["src/pm_sports/research/fair_probability.py", "src/pm_sports/research/provider_real_lifecycle.py", "src/pm_sports/research/lifecycle_token_selection.py"])
    for needle in forbidden:
        assert needle not in combined
