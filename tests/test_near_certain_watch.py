from __future__ import annotations

import csv
import json
from argparse import Namespace
from pathlib import Path

import pytest

from pm_sports.config import EffectiveConfig
from pm_sports.research.near_certain.near_certain_cache import update_cache
from pm_sports.research.near_certain.near_certain_watch import run_near_certain_watch


def args(**overrides):
    base = dict(
        iterations=2,
        interval_seconds=0,
        market_limit=100,
        orderbook_limit=20,
        min_price=0.97,
        max_price=0.995,
        min_volume=10000.0,
        max_days_to_expiry=14.0,
        min_net_return=0.005,
        run_forever=False,
        clear_screen=False,
        print_top_n=5,
        only_new=False,
        disable_cache=False,
        cache_window_hours=48.0,
        save_rejected=False,
        compact=False,
        verbose=False,
        sleep_jitter_seconds=0,
        continue_on_error=True,
        mock=True,
    )
    base.update(overrides)
    return Namespace(**base)


def cfg(tmp_path: Path) -> EffectiveConfig:
    return EffectiveConfig(data_dir=tmp_path / "data", config_path=None)


def candidate(mid="m1", tid="t1", ask=0.98, net=0.015, score=60, rec="WATCH"):
    return {
        "market_id": mid,
        "token_id": tid,
        "outcome": "Yes",
        "question": f"Question {mid}",
        "best_ask": ask,
        "net_return_if_correct": net,
        "confidence_score": score,
        "recommendation": rec,
        "cache_status": "new",
        "volume": 20000,
        "liquidity": 5000,
    }


def rejected():
    return [{"market_id": "r1", "token_id": "rt1", "question": "Rejected", "outcome": "Yes", "best_bid": 0.95, "best_ask": 0.96, "rejection_reason": "PRICE_BELOW_MIN", "filter_reason": "PRICE_BELOW_MIN", "category": "sports", "tags": "sports", "end_time": "", "spread": 0.01, "depth_top": 100, "volume": 20000, "volume_24h": 1000, "liquidity": 5000, "hours_to_expiry": 24, "days_to_expiry": 1, "gross_return_if_correct": 0.04, "estimated_fee": 0.001, "net_return_if_correct": 0.02, "net_return_per_day": 0.02, "confidence_score": 40, "risk_flags": "", "why_rejected_detail": "best_ask=0.96 below min_price=0.97", "alpha_family": "UNKNOWN"}]


def scan_result(rows, rejected_rows=None, errors=0):
    return {
        "rows": rows,
        "rejected_rows": rejected_rows or [],
        "metrics": {
            "markets_downloaded": 10,
            "markets_normalized": 10,
            "prebook_markets": 2,
            "orderbook_tokens_checked": 2,
            "candidates": len(rows),
            "rejected": len(rejected_rows or []),
            "high_confidence_research": sum(1 for r in rows if r.get("recommendation") == "HIGH_CONFIDENCE_RESEARCH"),
            "manual_review": sum(1 for r in rows if r.get("recommendation") == "REVIEW_MANUALLY"),
            "watch": sum(1 for r in rows if r.get("recommendation") == "WATCH"),
            "errors": errors,
        },
        "paths": {},
        "meta": {"errors": []},
    }


def sequenced(results):
    calls = []

    def scanner(**kwargs):
        calls.append(kwargs)
        item = results[min(len(calls) - 1, len(results) - 1)]
        if isinstance(item, BaseException):
            raise item
        return item

    scanner.calls = calls
    return scanner


def test_watch_runs_two_mock_iterations_and_active_second(tmp_path):
    scanner = sequenced([scan_result([candidate()]), scan_result([candidate(ask=0.98, net=0.015, score=60)])])
    result = run_near_certain_watch(cfg(tmp_path), args(), scanner=scanner, sleeper=lambda _: None)
    assert result.state.iterations_completed == 2
    assert result.summary["total_unique_candidates_seen"] == 1
    assert result.summary["candidates_seen_multiple_times"] == 1
    assert result.state.seen_candidates["m1|t1|Yes"].status == "ACTIVE"


def test_new_candidate_detected_first_iteration(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(iterations=1), scanner=sequenced([scan_result([candidate()])]), sleeper=lambda _: None)
    assert result.state.total_new_candidates == 1
    assert result.state.seen_candidates["m1|t1|Yes"].first_ask == 0.98


def test_disappeared_detected(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(), scanner=sequenced([scan_result([candidate()]), scan_result([])]), sleeper=lambda _: None)
    assert result.state.seen_candidates["m1|t1|Yes"].status == "DISAPPEARED"


def test_improved_and_worsened_detected(tmp_path):
    improved = run_near_certain_watch(cfg(tmp_path), args(), scanner=sequenced([scan_result([candidate(net=0.01, score=50)]), scan_result([candidate(net=0.02, score=55)])]), sleeper=lambda _: None)
    assert improved.state.seen_candidates["m1|t1|Yes"].status == "IMPROVED"
    worsened = run_near_certain_watch(cfg(tmp_path), args(), scanner=sequenced([scan_result([candidate(net=0.02, score=60)]), scan_result([candidate(net=0.01, score=50)])]), sleeper=lambda _: None)
    assert worsened.state.seen_candidates["m1|t1|Yes"].status == "WORSENED"


def test_compact_output_no_crash(tmp_path, capsys):
    run_near_certain_watch(cfg(tmp_path), args(iterations=1, compact=True), scanner=sequenced([scan_result([candidate()])]), sleeper=lambda _: None)
    assert "iter=1" in capsys.readouterr().out


def test_keyboard_interrupt_finalizes_summary(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(iterations=2), scanner=sequenced([KeyboardInterrupt()]), sleeper=lambda _: None)
    assert result.summary["interrupted"] is True
    assert result.paths["meta_json"].exists()


def test_save_rejected_writes_csv(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(iterations=1, save_rejected=True), scanner=sequenced([scan_result([candidate()], rejected())]), sleeper=lambda _: None)
    rejected_files = list((tmp_path / "data" / "reports" / "near_certain" / "rejected").glob("near_certain_rejected_*.csv"))
    assert rejected_files
    with rejected_files[0].open() as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["reason"] == "PRICE_BELOW_MIN"


def test_cache_marks_already_seen_recently(tmp_path):
    rows1 = [candidate()]
    rows2 = [candidate()]
    meta1 = update_cache(rows1, data_dir=tmp_path / "data", dedupe_window_hours=48)
    meta2 = update_cache(rows2, data_dir=tmp_path / "data", dedupe_window_hours=48)
    assert rows1[0]["should_alert"] is True
    assert rows2[0]["already_seen_recently"] is True
    assert rows2[0]["should_alert"] is False
    assert meta2["cache_repeated"] == 1


def test_disable_cache_bypasses_cache_arg(tmp_path):
    scanner = sequenced([scan_result([candidate()])])
    run_near_certain_watch(cfg(tmp_path), args(iterations=1, disable_cache=True), scanner=scanner, sleeper=lambda _: None)
    assert scanner.calls[0]["disable_cache"] is True


def test_failed_iteration_logs_error_and_continues(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(iterations=2), scanner=sequenced([RuntimeError("boom"), scan_result([candidate()])]), sleeper=lambda _: None)
    assert result.summary["failed_iterations"] == 1
    assert result.summary["successful_iterations"] == 1
    lines = (result.paths["log_jsonl"]).read_text().strip().splitlines()
    assert json.loads(lines[0])["status"] == "error"


def test_final_summary_generated(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(iterations=1), scanner=sequenced([scan_result([candidate(rec="HIGH_CONFIDENCE_RESEARCH", score=80)])]), sleeper=lambda _: None)
    assert result.paths["csv"].exists()
    assert result.paths["md"].exists()
    assert result.paths["latest_meta_json"].exists()
    assert result.summary["high_confidence_seen"] == 1


def test_metadata_no_secrets(tmp_path):
    result = run_near_certain_watch(cfg(tmp_path), args(iterations=1), scanner=sequenced([scan_result([candidate()])]), sleeper=lambda _: None)
    text = result.paths["meta_json"].read_text().lower()
    forbidden = ["private_key", "api_key", "bearer ", "sk-"]
    assert not any(word in text for word in forbidden)


def test_no_forbidden_trading_imports_or_calls_in_watch_module():
    text = Path("src/pm_sports/research/near_certain/near_certain_watch.py").read_text()
    forbidden = ["PaperBroker", "BacktestEngine", "PaperTrade", "live_paper_runner", "py_clob_client", "create_order", "post_order"]
    assert not any(term in text for term in forbidden)


def test_print_final_can_be_suppressed_without_skipping_artifacts(tmp_path, capsys):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
        print_final=False,
    )
    output = capsys.readouterr().out
    assert "# Near-certain watch final summary" not in output
    assert result.paths["csv"].exists()
    assert result.paths["md"].exists()
    assert result.paths["meta_json"].exists()


def test_default_print_final_prints_once(tmp_path, capsys):
    run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
    )
    output = capsys.readouterr().out
    assert output.count("# Near-certain watch final summary") == 1


def test_duration_minutes_computes_iterations(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=99, duration_minutes=1, interval_seconds=10),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.summary["iterations_planned"] == 6
    assert result.summary["iterations_completed"] == 6
    assert result.summary["planned_duration_seconds"] == 60.0


def test_iterations_explicit_priority_overrides_duration(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=2, duration_minutes=1, interval_seconds=10, iterations_explicit_priority=True),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.summary["iterations_planned"] == 2
    assert result.summary["iterations_completed"] == 2


def test_run_forever_overrides_duration_until_keyboard_interrupt(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(run_forever=True, duration_seconds=1, interval_seconds=0),
        scanner=sequenced([scan_result([candidate()]), KeyboardInterrupt()]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.summary["iterations_planned"] is None
    assert result.summary["interrupted"] is True


def test_session_artifacts_and_candidate_history_created(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, save_rejected=True),
        scanner=sequenced([scan_result([candidate()], rejected())]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.paths["session_summary_md"].exists()
    assert result.paths["session_summary_csv"].exists()
    assert result.paths["candidates_history_csv"].exists()
    assert result.paths["iteration_summaries_csv"].exists()
    assert result.paths["rejected_summary_csv"].exists()
    assert result.paths["artifacts_index_json"].exists()
    assert result.paths["filter_sensitivity_csv"].exists()
    assert result.paths["ladder_anomalies_csv"].exists()
    assert result.paths["domain_breakdown_csv"].exists()
    assert result.paths["alpha_family_summary_csv"].exists()
    rows = list(csv.DictReader(result.paths["candidates_history_csv"].open()))
    assert rows[0]["run_id"] == result.summary["run_id"]
    assert rows[0]["ask_change"] == ""


def test_rejected_examples_are_real_rows_limited_per_reason(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=2, rejected_examples_per_reason=1),
        scanner=sequenced([scan_result([candidate()], rejected()), scan_result([candidate()], rejected())]),
        sleeper=lambda _: None,
        print_final=False,
    )
    rows = list(csv.DictReader(result.paths["rejected_examples_csv"].open()))
    assert len(rows) == 1
    assert rows[0]["rejection_reason"] == "PRICE_BELOW_MIN"
    assert rows[0]["market_id"] == "r1"
    assert rows[0]["confidence_score_if_computed"] == "40"
    assert "below min_price" in rows[0]["why_rejected_detail"]


def test_alpha_family_and_sensitivity_dashboard_sections(tmp_path, capsys):
    run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, show_alpha_families=True, show_sensitivity_summary=True),
        scanner=sequenced([scan_result([candidate()], rejected())]),
        sleeper=lambda _: None,
    )
    output = capsys.readouterr().out
    assert "Alpha families:" in output
    assert "Filter sensitivity (hypothetical; official decision unchanged):" in output


def test_persistent_and_one_shot_candidates_detected(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=3),
        scanner=sequenced([
            scan_result([candidate("m1", "t1"), candidate("m2", "t2")]),
            scan_result([candidate("m1", "t1")]),
            scan_result([candidate("m1", "t1")]),
        ]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.summary["persistent_candidates"] == 1
    assert result.summary["one_shot_candidates"] == 1


def test_session_tracks_improved_and_worsened_events(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=3),
        scanner=sequenced([
            scan_result([candidate(net=0.01, score=50)]),
            scan_result([candidate(net=0.02, score=55)]),
            scan_result([candidate(net=0.01, score=45)]),
        ]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.summary["total_improved_events"] == 1
    assert result.summary["total_worsened_events"] == 1


def test_refresh_terminal_non_interactive_no_crash_and_no_clear(capsys, tmp_path):
    run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, refresh_terminal=True),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert "\033c" not in capsys.readouterr().out


def test_compact_mode_still_writes_full_session_reports(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, compact=True),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.paths["session_summary_md"].read_text()
    assert list(csv.DictReader(result.paths["candidates_history_csv"].open()))


def test_failed_iteration_counted_and_session_summary_generated(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1),
        scanner=sequenced([RuntimeError("boom")]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert result.summary["failed_iterations"] == 1
    assert result.paths["session_summary_meta_json"].exists()
    assert result.paths["errors_jsonl"].read_text()


def test_session_metadata_no_secrets(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
        print_final=False,
    )
    text = result.paths["session_summary_meta_json"].read_text().lower()
    forbidden = ["private_key", "api_key", "bearer ", "sk-"]
    assert not any(word in text for word in forbidden)


def test_no_show_final_table_suppresses_final_candidate_table_but_preserves_reports(tmp_path, capsys):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, compact=True, show_final_table=False),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
    )
    output = capsys.readouterr().out
    assert "# Near-certain watch final summary" in output
    assert "Final candidates:" not in output
    assert result.paths["session_summary_md"].exists()
    assert result.paths["csv"].exists()
    assert result.paths["md"].exists()


def test_show_final_table_prints_final_candidate_table(tmp_path, capsys):
    run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, compact=True, show_final_table=True),
        scanner=sequenced([scan_result([candidate()])]),
        sleeper=lambda _: None,
    )
    output = capsys.readouterr().out
    assert "Final candidates:" in output
    assert "Question m1" in output


def test_export_session_summary_false_suppresses_summary_files_but_keeps_trace_artifacts(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, export_session_summary=False, save_rejected=True),
        scanner=sequenced([scan_result([candidate()], rejected())]),
        sleeper=lambda _: None,
        print_final=False,
    )
    assert not result.paths["session_summary_md"].exists()
    assert not result.paths["session_summary_csv"].exists()
    assert not result.paths["session_summary_meta_json"].exists()
    assert result.paths["csv"].exists()
    assert result.paths["md"].exists()
    assert result.paths["meta_json"].exists()
    assert result.paths["iteration_summaries_csv"].exists()
    assert result.paths["candidates_history_csv"].exists()
    assert result.paths["rejected_summary_csv"].exists()
    assert result.paths["rejected_examples_csv"].exists()
    assert result.paths["errors_jsonl"].exists()
    assert result.paths["artifacts_index_json"].exists()

    latest = result.paths["session_dir"].parent / "latest"
    assert not (latest / "session_summary.md").exists()
    assert not (latest / "session_summary.csv").exists()
    assert not (latest / "session_summary.meta.json").exists()
    assert (latest / "iteration_summaries.csv").exists()
    assert (latest / "candidates_history.csv").exists()
    assert (latest / "rejected_summary.csv").exists()
    assert (latest / "rejected_examples.csv").exists()
    assert (latest / "filter_sensitivity.csv").exists()
    assert (latest / "ladder_anomalies.csv").exists()
    assert (latest / "domain_breakdown.csv").exists()
    assert (latest / "alpha_family_summary.csv").exists()
    assert (latest / "errors.jsonl").exists()
    assert (latest / "artifacts_index.json").exists()
    index = json.loads(result.paths["artifacts_index_json"].read_text())
    assert index["export_session_summary"] is False
    assert index["final_summary"] is None


def test_export_session_summary_false_removes_stale_latest_summary_aliases(tmp_path):
    stale_latest = tmp_path / "data" / "reports" / "near_certain" / "sessions" / "latest"
    stale_latest.mkdir(parents=True)
    for name in ("session_summary.md", "session_summary.csv", "session_summary.meta.json"):
        (stale_latest / name).write_text("stale previous run", encoding="utf-8")

    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, export_session_summary=False, save_rejected=True),
        scanner=sequenced([scan_result([candidate()], rejected())]),
        sleeper=lambda _: None,
        print_final=False,
    )

    latest = result.paths["session_dir"].parent / "latest"
    assert not (latest / "session_summary.md").exists()
    assert not (latest / "session_summary.csv").exists()
    assert not (latest / "session_summary.meta.json").exists()
    assert (latest / "iteration_summaries.csv").exists()
    assert (latest / "candidates_history.csv").exists()
    assert (latest / "rejected_summary.csv").exists()
    assert (latest / "rejected_examples.csv").exists()
    assert (latest / "filter_sensitivity.csv").exists()
    assert (latest / "ladder_anomalies.csv").exists()
    assert (latest / "domain_breakdown.csv").exists()
    assert (latest / "alpha_family_summary.csv").exists()
    assert (latest / "errors.jsonl").exists()
    assert (latest / "artifacts_index.json").exists()


def test_latest_session_aliases_mirror_key_artifacts_when_session_summary_exported(tmp_path):
    result = run_near_certain_watch(
        cfg(tmp_path),
        args(iterations=1, export_session_summary=True, save_rejected=True),
        scanner=sequenced([scan_result([candidate()], rejected())]),
        sleeper=lambda _: None,
        print_final=False,
    )
    latest = result.paths["session_dir"].parent / "latest"
    expected = {
        "session_summary.md",
        "session_summary.csv",
        "session_summary.meta.json",
        "iteration_summaries.csv",
        "candidates_history.csv",
        "rejected_summary.csv",
        "rejected_examples.csv",
        "filter_sensitivity.csv",
        "ladder_anomalies.csv",
        "domain_breakdown.csv",
        "alpha_family_summary.csv",
        "errors.jsonl",
        "artifacts_index.json",
    }
    assert expected <= {path.name for path in latest.iterdir()}
