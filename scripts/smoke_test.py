#!/usr/bin/env python3
"""Run the mock-safe smoke test without installing the package."""

import _bootstrap  # noqa: F401 - adds ./src for direct script execution
from pm_sports.cli import run_smoke_test

if __name__ == "__main__":
    print(run_smoke_test())
