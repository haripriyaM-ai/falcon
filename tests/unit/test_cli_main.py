"""Tests for the Falcon CLI skeleton."""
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
    assert "train" not in result.stdout
