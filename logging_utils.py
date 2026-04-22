"""Logging configuration."""

from __future__ import annotations

import logging
from pathlib import Path


def setup_logging(
    log_dir: Path, verbose: bool = False, dry_run: bool = False
) -> tuple[logging.Logger, Path | None]:
    logger = logging.getLogger("cognitive_trails")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    log_path: Path | None = None
    if not dry_run:
        log_dir.mkdir(parents=True, exist_ok=True)
        from datetime import datetime

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = log_dir / f"run_{timestamp}.log"
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    class ErrorOrVerboseFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            return verbose or record.levelno >= logging.ERROR

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(logging.INFO)
    stream_handler.addFilter(ErrorOrVerboseFilter())
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    logger.propagate = False
    return logger, log_path
