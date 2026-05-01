from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_direct_smoke_script_runs_and_prints_auditable_config_summary():
    root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "scripts/smoke_test.py"],
        cwd=root,
        check=True,
        text=True,
        capture_output=True,
    )

    assert "# Backtest Report" in completed.stdout
    assert "config_hash" in completed.stdout
    assert "strict_backtest" in completed.stdout
    assert "partial_fills_count" in completed.stdout
    assert "## Effective config" in completed.stdout
