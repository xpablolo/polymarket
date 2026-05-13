from __future__ import annotations

import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest

from pm_sports.config import load_effective_config
from pm_sports.data.loaders import load_external_odds_csv
from pm_sports.research.football_odds_provider_collection import apply_bookmaker_selection, collect_football_odds
from pm_sports.research.football_odds_validation import validate_football_odds_csv


FIELDS = [
    "timestamp",
    "event_name",
    "home_team",
    "away_team",
    "start_time",
    "sport",
    "league",
    "market_type",
    "bookmaker",
    "bookmaker_key",
    "provider_market_key",
    "provider",
    "outcome",
    "decimal_odds",
    "line",
    "handicap",
    "source",
    "notes",
    "event_id_external",
    "is_live",
    "period",
]


def _cfg(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def _row(bookmaker_key: str, outcome: str, odds: float, *, market_type: str = "match_winner", line: str = "", event: str = "Arsenal vs Fulham") -> dict[str, object]:
    return {
        "timestamp": "2026-05-01T19:30:41Z",
        "event_name": event,
        "home_team": event.split(" vs ")[0],
        "away_team": event.split(" vs ")[1],
        "start_time": "2026-05-02T16:30:00Z",
        "sport": "football",
        "league": "Premier League",
        "market_type": market_type,
        "bookmaker": bookmaker_key.title(),
        "bookmaker_key": bookmaker_key,
        "provider_market_key": "totals" if market_type == "over_under" else "h2h",
        "provider": "the_odds_api",
        "outcome": outcome,
        "decimal_odds": odds,
        "line": line,
        "handicap": "",
        "source": "the_odds_api",
        "notes": "",
        "event_id_external": event.lower().replace(" ", "-"),
        "is_live": "false",
        "period": "full_time",
    }


def _write_csv(path: Path, rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in FIELDS})
    return path


def _valid_h2h_rows(bookmaker_key: str) -> list[dict[str, object]]:
    return [
        _row(bookmaker_key, "Arsenal", 2.0),
        _row(bookmaker_key, "Draw", 4.0),
        _row(bookmaker_key, "Fulham", 4.0),
    ]


def test_same_outcome_across_two_bookmakers_is_not_duplicate_error(tmp_path):
    csv_path = _write_csv(tmp_path / "odds.csv", [*_valid_h2h_rows("bet365"), *_valid_h2h_rows("williamhill")])
    rows, summary, _ = validate_football_odds_csv(csv_path, _cfg(tmp_path), tmp_path, save_artifacts=False)
    assert summary["valid"] is True
    assert summary["valid_groups"] == 2
    assert summary["warning_counts"] == {}
    assert len({row["external_group_id"] for row in rows}) == 2


def test_same_outcome_twice_within_same_bookmaker_group_is_duplicate_error(tmp_path):
    rows_in = [*_valid_h2h_rows("bet365"), _row("bet365", "Arsenal", 2.05)]
    csv_path = _write_csv(tmp_path / "odds.csv", rows_in)
    _, summary, _ = validate_football_odds_csv(csv_path, _cfg(tmp_path), tmp_path, save_artifacts=False)
    assert summary["valid"] is False
    assert summary["warning_counts"]["DUPLICATE_OUTCOME_WITHIN_BOOKMAKER_GROUP"] >= 1


def test_1x2_bet365_validates_independently_from_williamhill(tmp_path):
    csv_path = _write_csv(tmp_path / "odds.csv", [*_valid_h2h_rows("bet365"), *_valid_h2h_rows("williamhill")])
    _, summary, _ = validate_football_odds_csv(csv_path, _cfg(tmp_path), tmp_path, save_artifacts=False)
    assert summary["valid_groups_by_bookmaker"] == {"bet365": 1, "williamhill": 1}


def test_over_under_same_line_validates_independently_by_bookmaker(tmp_path):
    rows = [
        _row("bet365", "Over", 1.91, market_type="over_under", line="2.5"),
        _row("bet365", "Under", 1.91, market_type="over_under", line="2.5"),
        _row("williamhill", "Over", 1.90, market_type="over_under", line="2.5"),
        _row("williamhill", "Under", 1.92, market_type="over_under", line="2.5"),
    ]
    _, summary, _ = validate_football_odds_csv(_write_csv(tmp_path / "odds.csv", rows), _cfg(tmp_path), tmp_path, save_artifacts=False)
    assert summary["valid"] is True
    assert summary["valid_groups"] == 2


def test_over_under_different_lines_are_separate_groups(tmp_path):
    rows = [
        _row("bet365", "Over", 1.91, market_type="over_under", line="2.5"),
        _row("bet365", "Under", 1.91, market_type="over_under", line="2.5"),
        _row("bet365", "Over", 1.80, market_type="over_under", line="3.5"),
        _row("bet365", "Under", 2.05, market_type="over_under", line="3.5"),
    ]
    loaded = load_external_odds_csv(_write_csv(tmp_path / "odds.csv", rows))
    assert len({row["external_group_id"] for row in loaded}) == 2


def test_overround_is_per_bookmaker_group(tmp_path):
    rows = [*_valid_h2h_rows("bet365"), *_valid_h2h_rows("williamhill")]
    loaded = load_external_odds_csv(_write_csv(tmp_path / "odds.csv", rows))
    by_bookmaker = {row["bookmaker_key"]: row["bookmaker_overround"] for row in loaded}
    assert by_bookmaker["bet365"] == pytest.approx(0.0)
    assert by_bookmaker["williamhill"] == pytest.approx(0.0)


def test_bookmakers_filter_keeps_selected_only():
    rows = [*_valid_h2h_rows("bet365"), *_valid_h2h_rows("williamhill")]
    selected = apply_bookmaker_selection(rows, mode="filter", bookmakers="bet365", bookmaker_priority=[], max_bookmakers_per_event=5)
    assert {row["bookmaker_key"] for row in selected["rows"]} == {"bet365"}
    assert len(selected["filtered_out_rows"]) == 3


def test_priority_mode_selects_first_available_bookmaker():
    rows = [*_valid_h2h_rows("williamhill"), *_valid_h2h_rows("bet365")]
    selected = apply_bookmaker_selection(rows, mode="priority", bookmakers=None, bookmaker_priority=["pinnacle", "bet365", "williamhill"], max_bookmakers_per_event=5)
    assert {row["bookmaker_key"] for row in selected["rows"]} == {"bet365"}
    assert selected["selected_bookmakers"] == ["bet365"]


def test_provider_collect_priority_metadata_has_no_api_key(tmp_path):
    result = collect_football_odds(provider="the_odds_api", sport_key="soccer_epl", regions="uk", markets="h2h,totals", odds_format="decimal", bookmakers=None, mock=True, config=_cfg(tmp_path), bookmaker_selection_mode="priority", bookmaker_priority=["mockbook_uk"])
    meta_text = result["paths"]["report_meta_json"].read_text(encoding="utf-8")
    assert result["provider_metadata"]["bookmaker_selection_mode"] == "priority"
    assert result["provider_metadata"]["selected_bookmakers"] == ["mockbook_uk"]
    assert "api_key" not in meta_text.lower()
    assert "THE_ODDS_API_KEY" not in meta_text
