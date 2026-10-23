"""Tests for the Falcon CLI skeleton."""
from typer.testing import CliRunner

from falcon.cli.main import app

runner = CliRunner()


def test_falcon_help_runs() -> None:
    """Verifies that falcon --help runs and lists no commands that do not exist yet."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Falcon: A Predictive Framework" in result.stdout
    # Verify no un-implemented commands are listed
    assert "Commands" not in result.stdout
