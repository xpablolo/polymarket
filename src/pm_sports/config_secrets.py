"""Safe local secret loading helpers.

This module intentionally loads only a project-local `.env` path when asked.
It never searches parent directories, never prints secret values, and is used
only for read-only provider credentials such as THE_ODDS_API_KEY.
"""

from __future__ import annotations

import os
from pathlib import Path

try:  # python-dotenv is optional in this project.
    from dotenv import load_dotenv as _python_dotenv_load_dotenv
except Exception:  # pragma: no cover - exercised when dependency is absent
    _python_dotenv_load_dotenv = None


def load_local_env_if_present(project_root: Path) -> bool:
    """Load `project_root/.env` if it exists; return whether the file exists.

    Uses an explicit `dotenv_path` and does not search parent directories.
    """
    dotenv_path = Path(project_root) / ".env"
    if not dotenv_path.exists():
        return False
    if _python_dotenv_load_dotenv is not None:
        _python_dotenv_load_dotenv(dotenv_path=dotenv_path, override=False)
        return True
    _fallback_load_dotenv(dotenv_path)
    return True


def _fallback_load_dotenv(dotenv_path: Path) -> None:
    """Minimal dotenv parser for KEY=VALUE lines, preserving existing env."""
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip().strip('"').strip("'")
        os.environ[key] = value


def is_secret_loaded(name: str) -> bool:
    """Return true when an env var exists without exposing its value."""
    return bool(os.getenv(name))


__all__ = ["is_secret_loaded", "load_local_env_if_present"]
