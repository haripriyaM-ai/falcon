"""Tests for the Falcon CLI skeleton."""
from typing import Any

import pytest
from typer.testing import CliRunner

from falcon.cli.main import app

runner = CliRunner()


def test_falcon_help_runs() -> None:
    """Verifies that falcon --help runs and lists no commands that do not exist yet."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Falcon: A Predictive Framework" in result.stdout
    # Verify implemented commands are listed and unimplemented ones are not
    assert "check" in result.stdout
    assert "serve" in result.stdout
    assert "train" not in result.stdout


def test_falcon_serve_invokes_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-10.1: falcon serve binds to 127.0.0.1:8765 by default."""
    called: dict[str, Any] = {}

    def mock_run(api_app: Any, host: str, port: int) -> None:
        called["host"] = host
        called["port"] = port

    monkeypatch.setattr("uvicorn.run", mock_run)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0
    assert called["host"] == "127.0.0.1"
    assert called["port"] == 8765
