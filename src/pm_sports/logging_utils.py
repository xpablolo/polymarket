"""Logging helpers for CLI, scripts, and future runners."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any


def setup_logging(level: str | int = "INFO", *, config_path: str | Path | None = None) -> None:
    """Configure stdlib logging without requiring PyYAML.

    ``config_path`` is accepted for compatibility with ``config/logging.yaml``;
    full dictConfig/YAML loading can be added later if the project needs it.
    """
    numeric_level = logging.getLevelName(level.upper()) if isinstance(level, str) else level
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO
    logging.basicConfig(level=numeric_level, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


def get_logger(name: str, **context: Any) -> logging.LoggerAdapter[Any] | logging.Logger:
    logger = logging.getLogger(name)
    return logging.LoggerAdapter(logger, context) if context else logger


__all__ = ["setup_logging", "get_logger"]
