from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.config import load_effective_config
from pm_sports.data.football_market_parsing import parse_football_market_terms
from pm_sports.data.loaders import load_external_odds_csv
from pm_sports.data.market_universe import infer_market_type
from pm_sports.research.external_fair_value import build_external_fair_value_rows, candidate_rejection_reason, fair_value_metrics, load_review_csv, prepare_candidate_review_csv, save_external_fair_value_report
from pm_sports.research.football_candidate_audit import audit_football_candidates, suspicious_reasons
from pm_sports.research.football_matching import match_polymarket_to_external


ODDS_FIELDS = [
    "timestamp",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "market_type",
    "bookmaker",
    "outcome",
    "decimal_odds",
    "event_id_external",
    "source",
    "is_live",
    "period",
    "line",
    "handicap",
    "raw_json",
]


def _write_odds(path: Path, rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ODDS_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in ODDS_FIELDS})
    return path


def _odds(
    *,
    event_id: str = "lee-bur",
    event_name: str = "Leeds United FC vs Burnley FC",
    home: str = "Leeds United FC",
    away: str = "Burnley FC",
    market_type: str = "over_under",
    outcome: str = "Over",
    odds: float = 2.0,
    line: str = "2.5",
    start_time: str = "2026-05-03T16:30:00Z",
) -> dict[str, object]:
    return {
        "timestamp": "2026-05-01T12:00:00Z",
        "event_name": event_name,
        "home_team": home,
        "away_team": away,
        "start_time": start_time,
        "sport": "football",
        "league": "Premier League",
        "market_type": market_type,
        "bookmaker": "Book",
        "outcome": outcome,
        "decimal_odds": odds,
        "event_id_external": event_id,
        "source": "test",
        "is_live": "false",
        "period": "full_time",
        "line": line,
        "handicap": "",
        "raw_json": "",
    }


def _rows(tmp_path: Path, rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return load_external_odds_csv(_write_odds(tmp_path / "odds.csv", rows))


def _market(**overrides: object) -> dict[str, object]:
    market = {
        "market_id": "pm-lee-bur-ou25",
        "event_id": "pm-event",
        "question": "Leeds United FC vs Burnley FC O/U 2.5 goals",
        "slug": "leeds-burnley-ou-25",
        "event_slug": "leeds-burnley",
        "description": "Premier League football full time",
        "rules": "90 minutes only",
        "sport": "football",
        "league": "Premier League",
        "market_type": "over_under",
        "market_type_confidence": "high",
        "start_time": "2026-05-03T16:30:00Z",
        "outcomes": ["Over", "Under"],
        "clobTokenIds": ["tok-over", "tok-under"],
        "enable_order_book": True,
        "liquidity": 100.0,
        "volume_24h": 100.0,
    }
    market.update(overrides)
    parsed = parse_football_market_terms(market)
    market.update({key: value for key, value in parsed.items() if key != "pm_market_type"})
    return market


def _snapshot(**overrides: object) -> dict[str, object]:
    snap = {
        "market_id": "pm-lee-bur-ou25",
        "event_id": "pm-event",
        "token_id": "tok-over",
        "outcome": "Over",
        "sport": "football",
        "market_type": "over_under",
        "best_bid": 0.40,
        "best_ask": 0.42,
        "mid": 0.41,
        "spread": 0.02,
        "depth_top": 100.0,
    }
    snap.update(overrides)
    return snap


def _review_flow_fixture(tmp_path: Path):
    odds_rows = [
        _odds(event_id="lee-bur", event_name="Leeds vs Burnley", home="Leeds", away="Burnley", market_type="over_under", outcome="Over", odds=1.30, line="2.5"),
        _odds(event_id="lee-bur", event_name="Leeds vs Burnley", home="Leeds", away="Burnley", market_type="over_under", outcome="Under", odds=4.00, line="2.5"),
        _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Arsenal", odds=1.50, line="", start_time="2026-05-02T16:30:00Z"),
        _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Draw", odds=6.00, line="", start_time="2026-05-02T16:30:00Z"),
        _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Fulham", odds=10.00, line="", start_time="2026-05-02T16:30:00Z"),
    ]
    external_rows = _rows(tmp_path, odds_rows)
    markets = [
        _market(
            market_id="2011794",
            question="Leeds United FC vs. Burnley FC: O/U 2.5",
            slug="leeds-burnley-ou-25",
            event_slug="leeds-burnley",
            start_time="2026-05-03T16:30:00Z",
            outcomes=["Over", "Under"],
            clobTokenIds=[
                "112483683434484836678748482832719807465289541587350594653864185988895941419634",
                "66094654874729683878154463403895469777960617658443427819927180587957611600776",
            ],
        ),
        _market(
            market_id="2019027",
            question="Will Arsenal FC win on 2026-05-02?",
            slug="arsenal-win",
            event_slug="arsenal-fulham",
            market_type="match_winner",
            start_time="2026-05-02T16:30:00Z",
            outcomes=["Yes", "No"],
            clobTokenIds=[
                "78701775620178553180471269810733093797908221696367375902847334236432735815765",
                "9051958124370658812563778849107436647274967727656769497064627894622339079817",
            ],
        ),
        _market(
            market_id="2019031",
            question="Will Fulham FC win on 2026-05-02?",
            slug="fulham-win",
            event_slug="arsenal-fulham",
            market_type="match_winner",
            start_time="2026-05-02T16:30:00Z",
            outcomes=["Yes", "No"],
            clobTokenIds=[
                "18546105335652622381489300343302021037806614584275784428340145571204074449314",
                "92213116008739741430304732570214053214428654562875392719198018220056194369741",
            ],
        ),
    ]
    snapshots = [
        _snapshot(market_id="2011794", token_id="112483683434484836678748482832719807465289541587350594653864185988895941419634", outcome="Over", best_bid=0.69, best_ask=0.70),
        _snapshot(market_id="2011794", token_id="66094654874729683878154463403895469777960617658443427819927180587957611600776", outcome="Under", best_bid=0.30, best_ask=0.31),
        _snapshot(market_id="2019027", token_id="78701775620178553180471269810733093797908221696367375902847334236432735815765", outcome="Yes", market_type="match_winner", best_bid=0.75, best_ask=0.76),
        _snapshot(market_id="2019027", token_id="9051958124370658812563778849107436647274967727656769497064627894622339079817", outcome="No", market_type="match_winner", best_bid=0.24, best_ask=0.25),
        _snapshot(market_id="2019031", token_id="18546105335652622381489300343302021037806614584275784428340145571204074449314", outcome="Yes", market_type="match_winner", best_bid=0.07, best_ask=0.08),
        _snapshot(market_id="2019031", token_id="92213116008739741430304732570214053214428654562875392719198018220056194369741", outcome="No", market_type="match_winner", best_bid=0.92, best_ask=0.93),
    ]
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    return cfg, markets, snapshots, external_rows


def _write_fair_rows_csv(path: Path, rows: list[dict[str, object]]) -> Path:
    fieldnames = list(dict.fromkeys(key for row in rows for key in row.keys()))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def test_parse_pm_line_ou_25():
    parsed = parse_football_market_terms({"question": "Leeds vs Burnley O/U 2.5", "market_type": "over_under"})
    assert parsed["pm_line"] == pytest.approx(2.5)


def test_parse_pm_handicap_spread_minus_15():
    parsed = parse_football_market_terms({"question": "Spread: Leeds United FC (-1.5)", "market_type": "spread"})
    assert parsed["pm_handicap"] == pytest.approx(-1.5)


def test_over_under_exact_line_accepts(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.90), _odds(outcome="Under", odds=1.95)])
    result = match_polymarket_to_external([_market()], rows)
    assert result["matched"][0]["decision"] == "MATCH_HIGH_CONFIDENCE"


def test_over_under_line_mismatch_rejects(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.90, line="3.5"), _odds(outcome="Under", odds=1.95, line="3.5")])
    result = match_polymarket_to_external([_market()], rows)
    assert any(item["decision"] == "REJECT_OVER_UNDER_LINE_MISMATCH" for item in result["possible_matches"])
    assert not result["matched"]


def test_external_25_does_not_match_multiple_pm_over_under_lines(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.90, line="2.5"), _odds(outcome="Under", odds=1.95, line="2.5")])
    markets = [
        _market(market_id="ou15", question="Leeds United FC vs Burnley FC O/U 1.5 goals", slug="ou-15"),
        _market(market_id="ou25", question="Leeds United FC vs Burnley FC O/U 2.5 goals", slug="ou-25"),
        _market(market_id="ou35", question="Leeds United FC vs Burnley FC O/U 3.5 goals", slug="ou-35"),
    ]
    result = match_polymarket_to_external(markets, rows)
    assert [item["market"]["market_id"] for item in result["matched"]] == ["ou25"]
    assert sum(1 for item in result["possible_matches"] if item["decision"] == "REJECT_OVER_UNDER_LINE_MISMATCH") >= 2


def test_correct_score_rejected_unsupported():
    cfg = load_effective_config()
    row = {
        "match_status": "matched",
        "implied_prob_devigged": 0.2,
        "market_type": "correct_score",
        "external_market_type": "correct_score",
        "match_confidence": "high",
        "match_decision": "MATCH_HIGH_CONFIDENCE",
        "best_bid": 0.1,
        "best_ask": 0.12,
        "spread": 0.02,
        "depth_top": 100,
        "overround": 0.02,
        "edge_net": 0.08,
    }
    assert candidate_rejection_reason(row, cfg) == "CORRECT_SCORE_NOT_SUPPORTED_YET"


def test_spread_classified_spread_not_player_market():
    assert infer_market_type(question="Spread: Leeds United FC (-1.5)", outcomes=["Yes", "No"]) in {"spread", "handicap"}


def test_will_arsenal_win_yes_uses_arsenal_probability(tmp_path):
    rows = _rows(
        tmp_path,
        [
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Arsenal", odds=2.0, line=""),
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Draw", odds=4.0, line=""),
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Fulham", odds=4.0, line=""),
        ],
    )
    market = _market(market_id="ars-win", question="Will Arsenal win?", slug="arsenal-win", market_type="match_winner", outcomes=["Yes", "No"])
    snap = _snapshot(market_id="ars-win", outcome="Yes", token_id="yes", market_type="match_winner")
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg)
    assert fair_rows[0]["implied_prob_devigged"] == pytest.approx(0.5)


def test_not_arsenal_complement_is_one_minus_arsenal(tmp_path):
    rows = _rows(
        tmp_path,
        [
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Arsenal", odds=2.0, line=""),
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Draw", odds=4.0, line=""),
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Fulham", odds=4.0, line=""),
        ],
    )
    market = _market(market_id="ars-win", question="Will Arsenal win?", slug="arsenal-win", market_type="match_winner", outcomes=["Yes", "No"])
    snap = _snapshot(market_id="ars-win", outcome="No", token_id="no", market_type="match_winner")
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg)
    assert fair_rows[0]["implied_prob_devigged"] == pytest.approx(0.5)
    assert fair_rows[0]["fair_prob_source"] == "COMPLEMENT_OF_EXTERNAL_OUTCOME"


def test_not_arsenal_is_not_fulham_probability(tmp_path):
    rows = _rows(
        tmp_path,
        [
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Arsenal", odds=2.0, line=""),
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Draw", odds=4.0, line=""),
            _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Fulham", odds=4.0, line=""),
        ],
    )
    market = _market(market_id="ars-win", question="Will Arsenal win?", slug="arsenal-win", market_type="match_winner", outcomes=["Yes", "No"])
    snap = _snapshot(market_id="ars-win", outcome="No", token_id="no", market_type="match_winner")
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg)
    assert fair_rows[0]["implied_prob_devigged"] != pytest.approx(0.25)


def test_candidate_sell_not_eligible_open_buy(tmp_path):
    rows = _rows(tmp_path, [_odds(market_type="two_way", outcome="Leeds United FC", odds=2.5, line=""), _odds(market_type="two_way", outcome="Burnley FC", odds=1.6666667, line="")])
    market = _market(question="Leeds United FC vs Burnley FC match winner", slug="leeds-burnley-winner", market_type="match_winner", outcomes=["Leeds United FC", "Burnley FC"])
    snap = _snapshot(outcome="Leeds United FC", market_type="match_winner", best_bid=0.70, best_ask=0.72)
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg)
    assert fair_rows[0]["candidate_sell"] is True
    assert fair_rows[0]["eligible_open_buy"] is False
    assert fair_rows[0]["eligible_for_paper"] is False


def test_no_review_eligible_for_paper_false(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.30), _odds(outcome="Under", odds=4.00)])
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    fair_rows, _ = build_external_fair_value_rows([_market()], [_snapshot(best_ask=0.60)], rows, cfg)
    assert fair_rows[0]["candidate"] is True
    assert fair_rows[0]["eligible_for_paper"] is False
    assert "MANUAL_REVIEW_REQUIRED" in fair_rows[0]["candidate_warning"]


def test_approved_review_eligible_for_paper_true_for_valid_open_buy(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.30), _odds(outcome="Under", odds=4.00)])
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    market = _market()
    snap = _snapshot(best_ask=0.60)
    review_rows = [{"market_id": market["market_id"], "token_id": snap["token_id"], "question": market["question"], "outcome": snap["outcome"], "external_event_name": "Leeds United FC vs Burnley FC", "external_outcome": "Over", "external_market_type": "over_under", "pm_line": 2.5, "external_line": 2.5, "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY"}]
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg, review_rows=review_rows)
    assert fair_rows[0]["eligible_for_paper"] is True


def test_rejected_review_eligible_for_paper_false(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.30), _odds(outcome="Under", odds=4.00)])
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    market = _market()
    snap = _snapshot(best_ask=0.60)
    review_rows = [{"market_id": market["market_id"], "token_id": snap["token_id"], "question": market["question"], "outcome": snap["outcome"], "review_status": "REJECTED"}]
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg, review_rows=review_rows)
    assert fair_rows[0]["eligible_for_paper"] is False
    assert "MANUAL_REVIEW_REJECTED" in fair_rows[0]["candidate_warning"]


def test_football_fair_value_no_paperbroker_backtestengine(tmp_path, monkeypatch):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)

    def explode(*args, **kwargs):
        raise AssertionError("football-fair-value must not run broker/backtest")

    monkeypatch.setattr(cli, "_engine_from_config", explode)
    monkeypatch.setattr(cli, "_broker_from_config", explode)
    output = cli.football_fair_value(_write_odds(tmp_path / "odds.csv", [_odds(outcome="Over"), _odds(outcome="Under")]))
    assert "Safety: research-only" in output


def test_audit_detects_suspicious_ou_mismatch(tmp_path):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    row = {
        "question": "Leeds vs Burnley O/U 1.5",
        "outcome": "Over",
        "market_id": "m",
        "token_id": "t",
        "market_type": "over_under",
        "pm_line": "1.5",
        "external_line": "2.5",
        "candidate": "True",
        "candidate_sell": "False",
        "eligible_close_sell": "False",
        "eligible_for_paper": "False",
        "best_bid": "0.40",
        "best_ask": "0.42",
        "depth_top": "100",
        "buy_net_edge": "0.05",
        "sell_net_edge": "0",
    }
    assert "OVER_UNDER_LINE_MISMATCH" in suspicious_reasons(row)
    csv_path = tmp_path / "fv.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)
    result = audit_football_candidates(csv_path, cfg, tmp_path)
    assert result["metrics"]["line_mismatch"] == 1
    assert result["csv"].exists()


def test_prepare_football_paper_review_creates_six_candidate_rows_and_actions(tmp_path):
    cfg, markets, snapshots, external_rows = _review_flow_fixture(tmp_path)
    fair_rows, match_result = build_external_fair_value_rows(markets, snapshots, external_rows, cfg)
    metrics_before = fair_value_metrics(fair_rows, match_result)
    assert metrics_before["research_candidates"] == 6
    assert metrics_before["missing_manual_review"] == 6
    fair_csv = _write_fair_rows_csv(tmp_path / "fair.csv", fair_rows)
    result = prepare_candidate_review_csv(fair_csv, tmp_path / "review.csv", cfg)
    rows = result["rows"]
    assert result["metrics"]["research_candidates"] == 6
    assert sum(1 for row in rows if row["paper_action_approval"] == "APPROVED_OPEN_BUY") == 3
    assert sum(1 for row in rows if row["paper_action_approval"] == "BLOCKED_SELL_NO_POSITION") == 3
    assert all(row["review_status"] == "APPROVED" for row in rows)
    assert result["csv"].exists()
    assert result["meta"].exists()


def test_football_fair_value_with_candidate_review_yields_three_ready_rows(tmp_path, monkeypatch):
    cfg, markets, snapshots, external_rows = _review_flow_fixture(tmp_path)
    fair_rows, _ = build_external_fair_value_rows(markets, snapshots, external_rows, cfg)
    review_result = prepare_candidate_review_csv(_write_fair_rows_csv(tmp_path / "fair.csv", fair_rows), tmp_path / "review.csv", cfg)
    reviewed_rows, match_result = build_external_fair_value_rows(markets, snapshots, external_rows, cfg, review_rows=load_review_csv(review_result["csv"]))
    metrics = fair_value_metrics(reviewed_rows, match_result)
    assert metrics["research_candidates"] == 6
    assert metrics["approved_candidates"] == 6
    assert metrics["approved_open_buy_candidates"] == 3
    assert metrics["eligible_for_paper"] == 3
    assert metrics["missing_manual_review"] == 0
    assert metrics["sell_candidates_blocked_no_position"] == 3
    assert all(not row["eligible_for_paper"] for row in reviewed_rows if row["candidate_sell"])

    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)
    monkeypatch.setattr(cli, "load_latest_market_universe", lambda data_dir, universe_profile="football_only": markets)
    monkeypatch.setattr(cli, "load_latest_orderbook_snapshots", lambda data_dir, universe_profile="football_only": snapshots)
    odds_csv = _write_odds(tmp_path / "cli_odds.csv", [
        _odds(event_id="lee-bur", event_name="Leeds vs Burnley", home="Leeds", away="Burnley", market_type="over_under", outcome="Over", odds=1.30, line="2.5"),
        _odds(event_id="lee-bur", event_name="Leeds vs Burnley", home="Leeds", away="Burnley", market_type="over_under", outcome="Under", odds=4.00, line="2.5"),
        _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Arsenal", odds=1.50, line="", start_time="2026-05-02T16:30:00Z"),
        _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Draw", odds=6.00, line="", start_time="2026-05-02T16:30:00Z"),
        _odds(event_id="ars-ful", event_name="Arsenal vs Fulham", home="Arsenal", away="Fulham", market_type="1x2", outcome="Fulham", odds=10.00, line="", start_time="2026-05-02T16:30:00Z"),
    ])
    output = cli.football_fair_value(odds_csv, review_csv=review_result["csv"])
    assert "eligible_for_paper: 3" in output
    assert "missing_manual_review: 0" in output


def test_review_join_token_market_outcome_works_and_token_mismatch_does_not_approve(tmp_path):
    rows = _rows(tmp_path, [_odds(outcome="Over", odds=1.30), _odds(outcome="Under", odds=4.00)])
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    market = _market()
    snap = _snapshot(best_ask=0.60)
    matching_review = [{"market_id": market["market_id"], "token_id": snap["token_id"], "outcome": snap["outcome"], "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY"}]
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg, review_rows=matching_review)
    assert fair_rows[0]["eligible_for_paper"] is True

    mismatched_review = [{"market_id": market["market_id"], "token_id": "wrong-token", "question": market["question"], "outcome": snap["outcome"], "review_status": "APPROVED", "paper_action_approval": "APPROVED_OPEN_BUY"}]
    fair_rows, _ = build_external_fair_value_rows([market], [snap], rows, cfg, review_rows=mismatched_review)
    assert fair_rows[0]["review_status"] == "MISSING"
    assert fair_rows[0]["eligible_for_paper"] is False


def test_ready_for_paper_csv_contains_only_three_open_buy_rows(tmp_path):
    cfg, markets, snapshots, external_rows = _review_flow_fixture(tmp_path)
    fair_rows, _ = build_external_fair_value_rows(markets, snapshots, external_rows, cfg)
    review_result = prepare_candidate_review_csv(_write_fair_rows_csv(tmp_path / "fair.csv", fair_rows), tmp_path / "review.csv", cfg)
    reviewed_rows, match_result = build_external_fair_value_rows(markets, snapshots, external_rows, cfg, review_rows=load_review_csv(review_result["csv"]))
    paths = save_external_fair_value_report(reviewed_rows, match_result, cfg, tmp_path)
    ready_csv = paths["ready_for_paper_csv"]
    with ready_csv.open("r", encoding="utf-8", newline="") as handle:
        ready_rows = list(csv.DictReader(handle))
    assert len(ready_rows) == 3
    assert {row["paper_action_approval"] for row in ready_rows} == {"APPROVED_OPEN_BUY"}
    assert {row["outcome"] for row in ready_rows} == {"Over", "No", "Yes"}


def test_prepare_football_paper_review_no_paperbroker_backtestengine(tmp_path, monkeypatch):
    cfg, markets, snapshots, external_rows = _review_flow_fixture(tmp_path)
    fair_rows, _ = build_external_fair_value_rows(markets, snapshots, external_rows, cfg)
    fair_csv = _write_fair_rows_csv(tmp_path / "fair.csv", fair_rows)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)

    def explode(*args, **kwargs):
        raise AssertionError("prepare-football-paper-review must not run broker/backtest")

    monkeypatch.setattr(cli, "_engine_from_config", explode)
    monkeypatch.setattr(cli, "_broker_from_config", explode)
    output = cli.prepare_football_paper_review(fair_csv, output=tmp_path / "review.csv")
    assert "Safety: review CSV only" in output


def test_audit_reports_review_join_failures_and_alerts(tmp_path):
    cfg = replace(load_effective_config(), data_dir=tmp_path)
    rows = [
        {
            "question": "Q",
            "outcome": "Yes",
            "market_id": "m",
            "token_id": "t",
            "market_type": "match_winner",
            "candidate": "True",
            "candidate_buy": "True",
            "candidate_sell": "False",
            "eligible_for_paper": "False",
            "review_status": "MISSING",
            "paper_action_approval": "APPROVED_OPEN_BUY",
            "eligible_close_sell": "False",
        }
    ]
    csv_path = _write_fair_rows_csv(tmp_path / "fv.csv", rows)
    result = audit_football_candidates(csv_path, cfg, tmp_path)
    assert result["metrics"]["review_join_failures"] == 1
    assert result["metrics"]["missing_review"] == 1
    assert result["metrics"]["review_status_distribution"] == {"MISSING": 1}
    assert result["metrics"]["paper_action_approval_distribution"] == {"APPROVED_OPEN_BUY": 1}
    assert result["metrics"]["alerts"]
