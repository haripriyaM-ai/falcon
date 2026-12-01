"""Tests for falcon check command and verdict rendering (TRD §5.2, APP_FLOW F6.2)."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from falcon.cli.main import app
from falcon.domain.types import (
    EvidenceItem,
    Resolution,
    Tier,
    Verdict,
)
from falcon.storage.db import get_engine, run_migrations

runner = CliRunner()


@pytest.fixture
def cli_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "cli.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    return db_file


def test_cli_check_invalid_identifier(cli_db: Path) -> None:
    """Exit code 2 on invalid identifier (AC-03.3)."""
    result = runner.invoke(app, ["check", "http://bad.url", "-e", "pypi", "--db", str(cli_db)])
    assert result.exit_code == 2
    assert "cannot be a URL" in result.output


def test_cli_check_invalid_identifier_json(cli_db: Path) -> None:
    """Exit code 2 on invalid identifier with --json."""
    result = runner.invoke(
        app, ["check", "bad name with spaces", "-e", "pypi", "--json", "--db", str(cli_db)]
    )
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["error"]["code"] == "INVALID_IDENTIFIER"


def test_cli_check_unsupported_ecosystem(cli_db: Path) -> None:
    """Exit code 2 on unsupported ecosystem."""
    result = runner.invoke(app, ["check", "some-pkg", "-e", "cargo", "--db", str(cli_db)])
    assert result.exit_code == 2
    assert "Unsupported ecosystem" in result.output


def test_cli_check_model_missing_error(cli_db: Path) -> None:
    """Exit code 30 when required model is not available."""
    # When registry resolves or not_found without models, run_check raises ModelNotAvailable
    with patch("falcon.cli.main.run_check") as mock_check:
        from falcon.domain.errors import ModelNotAvailable
        mock_check.side_effect = ModelNotAvailable("No active Model A")

        result = runner.invoke(app, ["check", "some-pkg", "-e", "pypi", "--db", str(cli_db)])
        assert result.exit_code == 30
        assert "No active Model A" in result.output


def test_cli_check_low_verdict_exit_code_0(cli_db: Path) -> None:
    """Exit code 0 when verdict is LOW."""
    fake_verdict = Verdict(
        tier=Tier.LOW,
        category="NO_ANOMALY_SIGNALS",
        score=0.25,
        evidence=[EvidenceItem(code="B_SCORE", message="Anomaly score 0.25", value=0.25)],
        explanation="Package shows no distinguishing anomaly signals.",
        resolution=Resolution.RESOLVES,
        model_version_id=2,
        fusion_config_id=1,
        watchlisted=False,
    )
    with patch("falcon.cli.main.run_check", return_value=fake_verdict):
        result = runner.invoke(app, ["check", "requests", "-e", "pypi", "--db", str(cli_db)])
        assert result.exit_code == 0
        assert "LOW" in result.stdout
        assert "requests (pypi)" in result.stdout
        assert "Package shows no distinguishing anomaly signals." in result.stdout


def test_cli_check_review_verdict_exit_code_10(cli_db: Path) -> None:
    """Exit code 10 when verdict is REVIEW."""
    fake_verdict = Verdict(
        tier=Tier.REVIEW,
        category="POSSIBLY_HALLUCINATED",
        score=0.65,
        evidence=[EvidenceItem(code="A_SCORE", message="Hallucination score 0.65", value=0.65)],
        explanation="Package partly resembles hallucinated names.",
        resolution=Resolution.NOT_FOUND,
        model_version_id=1,
        fusion_config_id=1,
        watchlisted=False,
    )
    with patch("falcon.cli.main.run_check", return_value=fake_verdict):
        result = runner.invoke(app, ["check", "partly-fake", "-e", "pypi", "--db", str(cli_db)])
        assert result.exit_code == 10
        assert "REVIEW" in result.stdout
        assert "partly-fake (pypi)" in result.stdout


def test_cli_check_high_verdict_exit_code_20(cli_db: Path) -> None:
    """Exit code 20 when verdict is HIGH."""
    fake_verdict = Verdict(
        tier=Tier.HIGH,
        category="LIKELY_HALLUCINATED",
        score=0.92,
        evidence=[EvidenceItem(code="A_SCORE", message="Hallucination score 0.92", value=0.92)],
        explanation="Package strongly resembles hallucinated names.",
        resolution=Resolution.NOT_FOUND,
        model_version_id=1,
        fusion_config_id=1,
        watchlisted=False,
    )
    with patch("falcon.cli.main.run_check", return_value=fake_verdict):
        result = runner.invoke(app, ["check", "strongly-fake", "-e", "pypi", "--db", str(cli_db)])
        assert result.exit_code == 20
        assert "HIGH" in result.stdout
        assert "strongly-fake (pypi)" in result.stdout


def test_cli_check_json_output_shape(cli_db: Path) -> None:
    """--json output produces valid JSON matching TRD §5.1 shape."""
    fake_verdict = Verdict(
        tier=Tier.HIGH,
        category="LIKELY_HALLUCINATED",
        score=0.88,
        evidence=[
            EvidenceItem(code="REGISTRY_NOT_FOUND", message="Not found on PyPI"),
            EvidenceItem(code="A_SCORE", message="Score 0.88", value=0.88),
        ],
        explanation="Strongly resembles hallucinated names.",
        resolution=Resolution.NOT_FOUND,
        model_version_id=1,
        fusion_config_id=1,
        watchlisted=True,
    )
    with patch("falcon.cli.main.run_check", return_value=fake_verdict):
        result = runner.invoke(
            app, ["check", "fake-lib", "-e", "pypi", "--json", "--db", str(cli_db)]
        )
        assert result.exit_code == 20
        data = json.loads(result.stdout)
        assert data["identifier"] == "fake-lib"
        assert data["ecosystem"] == "pypi"
        assert data["tier"] == "HIGH"
        assert data["category"] == "LIKELY_HALLUCINATED"
        assert data["score"] == 0.88
        assert data["model_version_id"] == 1
        assert data["fusion_config_id"] == 1
        assert data["watchlisted"] is True
        assert len(data["evidence"]) == 2
        assert data["evidence"][0]["code"] == "REGISTRY_NOT_FOUND"


def test_cli_check_verbose_output(cli_db: Path) -> None:
    """-v displays verbose details."""
    fake_verdict = Verdict(
        tier=Tier.LOW,
        category="NO_ANOMALY_SIGNALS",
        score=0.15,
        evidence=[],
        explanation="No anomaly signals.",
        resolution=Resolution.RESOLVES,
        model_version_id=2,
        fusion_config_id=1,
        watchlisted=False,
    )
    with patch("falcon.cli.main.run_check", return_value=fake_verdict):
        result = runner.invoke(app, ["check", "requests", "-e", "pypi", "-v", "--db", str(cli_db)])
        assert result.exit_code == 0
        assert "Details:" in result.stdout
        assert "Resolution: resolves" in result.stdout
        assert "Model version ID: 2" in result.stdout
