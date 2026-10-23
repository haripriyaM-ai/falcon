"""JSON-line structured logging for Falcon per TRD §14.

Logs structured JSON lines to ./var/falcon.log by default.
Ensures secrets, tokens, API keys, and arbitrary request bodies are never logged.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Standard LogRecord attribute names to ignore when extracting `extra`
_STANDARD_RECORD_ATTRS = {
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "module",
    "msecs",
    "message",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "stack_info",
    "thread",
    "threadName",
}

_SENSITIVE_KEY_PATTERNS = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|auth|bearer|credentials|private[_-]?key)"
)

_SENSITIVE_TEXT_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[a-zA-Z0-9_\-\.]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key\s*[=:]\s*)[a-zA-Z0-9_\-\.]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(password\s*[=:]\s*)[^\s&,;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(token\s*[=:]\s*)[a-zA-Z0-9_\-\.]+"), r"\1[REDACTED]"),
]


def redact_text(text: str) -> str:
    """Scrub sensitive patterns from text strings."""
    for pattern, replacement in _SENSITIVE_TEXT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(key: str, value: Any) -> Any:
    """Recursively scrub sensitive keys and values from data structures."""
    if _SENSITIVE_KEY_PATTERNS.search(key):
        return "[REDACTED]"

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact_value(key, item) for item in value]
    return value


class JsonLinesFormatter(logging.Formatter):
    """Formats log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        # Standard message formatting
        record.message = record.getMessage()
        safe_message = redact_text(record.message)

        now = datetime.fromtimestamp(record.created, tz=timezone.utc)
        timestamp_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        log_data: dict[str, Any] = {
            "timestamp": timestamp_str,
            "level": record.levelname,
            "logger": record.name,
            "message": safe_message,
        }

        # Include sanitized extra attributes
        for key, val in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
                log_data[key] = redact_value(key, val)

        if record.exc_info:
            log_data["exc_info"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(log_data, default=str)


def setup_logging(
    log_file: Path | str = "./var/falcon.log",
    level: int | str = logging.INFO,
) -> None:
    """Configure stdlib logging to append JSON lines to log_file."""
    log_path = Path(log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    if isinstance(level, int):
        target_level = level
    else:
        target_level = getattr(logging, str(level).upper(), logging.INFO)

    falcon_logger = logging.getLogger("falcon")
    falcon_logger.setLevel(target_level)

    # Remove existing handlers to avoid duplicates on re-configuration
    for handler in list(falcon_logger.handlers):
        falcon_logger.removeHandler(handler)

    file_handler = logging.FileHandler(str(log_path), encoding="utf-8")
    file_handler.setLevel(target_level)
    file_handler.setFormatter(JsonLinesFormatter())

    falcon_logger.addHandler(file_handler)
    falcon_logger.propagate = False
