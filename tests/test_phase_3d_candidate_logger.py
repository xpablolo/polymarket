from __future__ import annotations

import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest

import pm_sports.cli as cli
from pm_sports.config import load_effective_config
from pm_sports.research import football_candidate_logger as logger


class FakeCLOB:
    def __init__(self, books: dict[str, dict]):
        self.books = books
        self.calls: list[str] = []

    def get_order_book(self, token_id: str) -> dict:
        self.calls.append(token_id)
        value = self.books.get(token_id)
        if isinstance(value, Exception):
            raise value
        return value or {"asset_id": token_id, "bids": [], "asks": []}


def _cfg(tmp_path: Path):
    return replace(load_effective_config(), data_dir=tmp_path)


def _write_ready(path: Path, rows: list[dict[str, object]]) -> Path:
    fields = [
        "question",
        "outcome",
        "market_id",
        "token_id",
        "best_ask",
        "implied_prob_devigged",
        "buy_net_edge",
        "depth_top",
        "paper_action_approval",
        "review_status",
        "review_notes",
        "eligible_for_paper",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})
    return path


def _candidate(**overrides: object) -> dict[str, object]:
    row = {
        "question": "Will Fulham FC win on 2026-05-02?",
        "outcome": "Yes",
        "market_id": "2019031",
        "token_id": "tok-fulham-yes",
        "best_ask": 0.12,
        "implied_prob_devigged": 0.1348314606741573,
        "buy_net_edge": 0.014831460674157304,
        "depth_top": 1000,
        "paper_action_approval": "APPROVED_OPEN_BUY",
        "review_status": "APPROVED",
        "review_notes": "approved",
        "eligible_for_paper": "True",
    }
    row.update(overrides)
    return row


def _book(token_id: str, *, bid: float | None = 0.10, ask: float | None = 0.12, bid_size: float = 10, ask_size: float = 20) -> dict:
    return {
        "asset_id": token_id,
        "bids": [] if bid is None else [{"price": str(bid), "size": str(bid_size)}],
        "asks": [] if ask is None else [{"price": str(ask), "size": str(ask_size)}],
    }


def test_load_ready_candidates_accepts_ready_csv_and_external_fv_filter(tmp_path):
    ready = _write_ready(tmp_path / "ready.csv", [_candidate(), _candidate(token_id="tok-no", eligible_for_paper="False")])
    rows = logger.load_ready_candidates(ready)
    assert [row["token_id"] for row in rows] == ["tok-fulham-yes"]

    # Ready CSVs have no eligible_for_paper column; all rows are already ready.
    ready_no_elig = tmp_path / "ready_no_elig.csv"
    with ready_no_elig.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["question", "outcome", "market_id", "token_id", "implied_prob_devigged"])
        writer.writeheader()
        writer.writerow({"question": "Q", "outcome": "Yes", "market_id": "m", "token_id": "tok", "implied_prob_devigged": "0.55"})
    assert len(logger.load_ready_candidates(ready_no_elig)) == 1


def test_mocked_orderbook_recalculates_edge_and_still_candidate(tmp_path):
    cfg = _cfg(tmp_path)
    candidate = _candidate(implied_prob_devigged=0.60)
    fake = FakeCLOB({"tok-fulham-yes": _book("tok-fulham-yes", bid=0.50, ask=0.55)})
    row = logger.log_candidate_snapshot(candidate, fake, cfg, iteration=1, source_ready_csv=tmp_path / "ready.csv")
    assert row["best_bid"] == 0.50
    assert row["best_ask"] == 0.55
    assert row["buy_net_edge"] == pytest.approx(0.05)
    assert row["is_still_candidate"] is True
    assert row["reason_if_not"] == ""


def test_edge_too_small_marks_lost_candidate(tmp_path):
    cfg = _cfg(tmp_path)
    row = logger.log_candidate_snapshot(_candidate(implied_prob_devigged=0.56), FakeCLOB({"tok-fulham-yes": _book("tok-fulham-yes", bid=0.54, ask=0.555)}), cfg, iteration=1, source_ready_csv=tmp_path / "ready.csv")
    assert row["is_still_candidate"] is False
    assert row["reason_if_not"] == "EDGE_TOO_SMALL"


def test_no_bid_ask_marks_lost_candidate(tmp_path):
    cfg = _cfg(tmp_path)
    row = logger.log_candidate_snapshot(_candidate(), FakeCLOB({"tok-fulham-yes": _book("tok-fulham-yes", bid=None, ask=None)}), cfg, iteration=1, source_ready_csv=tmp_path / "ready.csv")
    assert row["is_still_candidate"] is False
    assert row["reason_if_not"] == "NO_BID_ASK"


def test_spread_too_wide_marks_lost_candidate(tmp_path):
    cfg = _cfg(tmp_path)
    row = logger.log_candidate_snapshot(_candidate(implied_prob_devigged=0.90), FakeCLOB({"tok-fulham-yes": _book("tok-fulham-yes", bid=0.10, ask=0.80)}), cfg, iteration=1, source_ready_csv=tmp_path / "ready.csv")
    assert row["is_still_candidate"] is False
    assert row["reason_if_not"] == "SPREAD_TOO_WIDE"


def test_run_logger_writes_processed_and_report_with_config_hash_safety(tmp_path):
    cfg = _cfg(tmp_path)
    ready = _write_ready(tmp_path / "data" / "reports" / "football_only" / "football_ready_for_paper_latest.csv", [_candidate(implied_prob_devigged=0.60)])
    fake = FakeCLOB({"tok-fulham-yes": _book("tok-fulham-yes", bid=0.50, ask=0.55)})
    result = logger.run_football_candidate_log(
        ready_csv=ready,
        odds_csv=tmp_path / "odds.csv",
        review_csv=tmp_path / "review.csv",
        iterations=2,
        interval_seconds=0,
        config=cfg,
        client=fake,
    )
    assert result["metrics"]["candidates_tracked"] == 1
    assert result["metrics"]["snapshots_logged"] == 2
    assert result["metrics"]["final_still_candidates"] == 1
    assert fake.calls == ["tok-fulham-yes", "tok-fulham-yes"]
    assert result["paths"]["processed_csv"].exists()
    assert result["paths"]["processed_jsonl"].exists()
    assert result["paths"]["report_csv"].exists()
    assert result["paths"]["report_markdown"].exists()
    meta = json.loads(result["paths"]["report_meta_json"].read_text(encoding="utf-8"))
    assert meta["config_hash"] == cfg.config_hash
    assert meta["safety_flags"]["read_only_clob"] is True
    assert meta["safety_flags"]["orders_enabled"] is False
    md = result["paths"]["report_markdown"].read_text(encoding="utf-8")
    assert f"config_hash: `{cfg.config_hash}`" in md
    assert "public read-only CLOB" in md


def test_latest_ready_alias_created_from_timestamped_ready_csv(tmp_path):
    cfg = _cfg(tmp_path)
    reports_dir = tmp_path / "reports"
    timestamped = _write_ready(reports_dir / "football_ready_for_paper_20260501T202934Z.csv", [_candidate()])
    latest = reports_dir / "football_ready_for_paper_latest.csv"
    resolved = logger.resolve_ready_csv(latest, cfg.resolved_data_dir())
    assert resolved == latest
    assert latest.exists()
    assert latest.read_text(encoding="utf-8") == timestamped.read_text(encoding="utf-8")


def test_cli_candidate_log_does_not_call_broker_or_backtest(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(cli, "load_effective_config", lambda: cfg)

    def explode(*args, **kwargs):
        raise AssertionError("candidate logger must not call broker/backtest")

    monkeypatch.setattr(cli, "_engine_from_config", explode)
    monkeypatch.setattr(cli, "_broker_from_config", explode)

    def fake_run(**kwargs):
        return {
            "ready_csv": kwargs["ready_csv"],
            "metrics": {"candidates_tracked": 0, "snapshots_logged": 0, "final_still_candidates": 0, "final_lost_candidates": 0},
            "paths": {"report_markdown": tmp_path / "report.md"},
        }

    monkeypatch.setattr(cli, "run_football_candidate_log", fake_run)
    output = cli.football_candidate_log(tmp_path / "ready.csv", odds_csv=tmp_path / "odds.csv", review_csv=tmp_path / "review.csv", iterations=1, interval_seconds=0)
    assert "Safety: logging/research only" in output


def test_logger_source_has_no_paper_or_backtest_execution_imports():
    source = Path(logger.__file__).read_text(encoding="utf-8")
    for forbidden in ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner"]:
        assert forbidden not in source
