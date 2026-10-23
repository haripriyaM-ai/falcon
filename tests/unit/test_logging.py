"""Tests for Falcon JSON-line logging and secret redaction."""
import json
import logging
from pathlib import Path

from falcon.logging import JsonLinesFormatter, setup_logging


def test_json_lines_formatter_output(tmp_path: Path) -> None:
    """Verifies that log records are formatted as valid JSON lines with standard fields."""
    log_file = tmp_path / "falcon.log"
    setup_logging(log_file=log_file, level=logging.INFO)

    logger = logging.getLogger("falcon.test")
    logger.info("Test message", extra={"ecosystem": "pypi", "identifier": "requests"})

    # Read the log file
    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) >= 1
    last_record = json.loads(lines[-1])

    assert last_record["level"] == "INFO"
    assert last_record["logger"] == "falcon.test"
    assert last_record["message"] == "Test message"
    assert last_record["ecosystem"] == "pypi"
    assert last_record["identifier"] == "requests"
    assert "timestamp" in last_record


def test_secrets_and_credentials_are_redacted(tmp_path: Path) -> None:
    """Verifies that secrets, API keys, and authorization headers are never logged."""
    log_file = tmp_path / "falcon.log"
    setup_logging(log_file=log_file, level=logging.DEBUG)

    logger = logging.getLogger("falcon.test.security")
    logger.info(
        "Request with secret Bearer sk-1234567890abcdef and api_key=secretkey123",
        extra={
            "api_key": "super_secret_key",
            "token": "sensitive_token",
            "password": "my_password",
            "headers": {"Authorization": "Bearer sk-secret"},
        },
    )

    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    last_record = json.loads(lines[-1])

    # Check that plain secret strings do not appear anywhere in the line
    raw_line = lines[-1]
    assert "super_secret_key" not in raw_line
    assert "sensitive_token" not in raw_line
    assert "my_password" not in raw_line
    assert "sk-secret" not in raw_line

    # Verify redacted fields
    assert last_record.get("api_key") == "[REDACTED]"
    assert last_record.get("token") == "[REDACTED]"
    assert last_record.get("password") == "[REDACTED]"


def test_formatter_directly() -> None:
    """Verifies direct JsonLinesFormatter behavior."""
    formatter = JsonLinesFormatter()
    record = logging.LogRecord(
        name="falcon.core",
        level=logging.WARNING,
        pathname="core.py",
        lineno=42,
        msg="Candidate warning: %s",
        args=("fast-utils",),
        exc_info=None,
    )
    formatted = formatter.format(record)
    data = json.loads(formatted)
    assert data["level"] == "WARNING"
    assert data["message"] == "Candidate warning: fast-utils"
    assert "timestamp" in data
