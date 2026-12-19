"""Centralized logging configuration with sensitive data redaction."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from app.config.settings import get_default_data_dir


class SensitiveDataFilter(logging.Filter):
    """Redact potential passwords, tokens, cookies, and bank account numbers from logs."""

    PATTERNS = [
        (re.compile(r"(password\s*[=:]\s*)(\S+)", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"(token\s*[=:]\s*)(\S+)", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"(cookie\s*[=:]\s*)(\S+)", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"(authorization\s*[=:]\s*)(\S+)", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"(account_number\s*[=:]\s*)(\d+)", re.IGNORECASE), r"\1[REDACTED]"),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            msg = record.msg
            for pattern, replacement in self.PATTERNS:
                msg = pattern.sub(replacement, msg)
            record.msg = msg
        return True


def setup_logging(
    log_dir: Optional[Path] = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure root application logger with console and rotating file handlers."""
    target_dir = log_dir or (get_default_data_dir() / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "apc_system.log"

    root_logger = logging.getLogger("apc_system")
    root_logger.setLevel(level)

    if root_logger.handlers:
        return root_logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    redact_filter = SensitiveDataFilter()

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redact_filter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(redact_filter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    return root_logger


def create_job_file_handler(job_log_path: Path) -> logging.FileHandler:
    """Create a dedicated file handler for an extraction job's Logs/extraction_log.txt."""
    job_log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(job_log_path, encoding="utf-8")
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(SensitiveDataFilter())
    return handler
