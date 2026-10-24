"""Unit tests for CLI install wrapper (TRD §6.7, APP_FLOW F1, F6.3, AC-08.1-08.3)."""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import Engine

from falcon.cli.install_wrapper import (
    _validate_shell_safety,
    parse_npm_args,
    parse_pip_args,
    run_install_wrapper,
)
from falcon.domain.errors import InvalidIdentifier, ModelNotAvailable
from falcon.domain.types import (
    Ecosystem,
    Resolution,
    Tier,
    Verdict,
)
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    CheckRequestsRepository,
    DatasetSnapshotsRepository,
    FeedbackRepository,
    FusionConfigsRepository,
    ModelVersionsRepository,
    VerdictsRepository,
)


@pytest.fixture
def test_engine(tmp_path: Path) -> Engine:
    """Migrated database engine with valid entities for foreign keys."""
    db_file = tmp_path / "wrapper_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    snap_repo = DatasetSnapshotsRepository(engine)
    snap = snap_repo.create("test_snap", 10, "0" * 64, 42, "{}")

    mv_repo = ModelVersionsRepository(engine)
    mv_repo.create(
        model_type="A",
        version="v1",
        variant="A1",
        ecosystems_json='["pypi", "npm"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/a",
        artifact_sha256="1" * 64,
        feature_spec_sha256="2" * 64,
        seed=42,
        metrics_json="{}",
        is_active=0,
    )
    mv_repo.create(
        model_type="B",
        version="v1",
        variant="iforest",
        ecosystems_json='["pypi", "npm"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/b",
        artifact_sha256="3" * 64,
        feature_spec_sha256="4" * 64,
        seed=42,
        metrics_json="{}",
        is_active=0,
    )
    return engine


def _create_db_verdict(
    engine: Engine,
    name: str,
    eco: Ecosystem,
    res: Resolution,
    tier: Tier,
    category: str,
    score: float | None = None,
) -> Verdict:
    """Helper to persist a real verdict row in the test DB for feedback FK validity."""
    chk = CheckRequestsRepository(engine).create(
        source="cli",
        raw_identifier=name,
        ecosystem=eco.value,
        status="ok",
        normalized_name=name,
    )
    fc = FusionConfigsRepository(engine).get_active()
    assert fc is not None
    mv_id = 1 if res == Resolution.NOT_FOUND else (2 if res == Resolution.RESOLVES else None)
    v_row = VerdictsRepository(engine).create(
        check_request_id=chk.id,
        ecosystem=eco.value,
        normalized_name=name,
        resolution=res.value,
        tier=tier.value,
        category=category,
        score=score,
        model_version_id=mv_id,
        fusion_config_id=fc.id,
        explanation=f"Test explanation for {name}",
    )
    return Verdict(
        tier=tier,
        category=category,
        score=score,
        evidence=[],
        explanation=f"Test explanation for {name}",
        resolution=res,
        model_version_id=mv_id,
        fusion_config_id=fc.id,
        watchlisted=False,
        id=v_row.id,
        created_at=v_row.created_at,
    )


# =============================================================================
# 1. Spec Parsing Tests (TRD §6.7)
# =============================================================================


def test_parse_pip_args_plain_and_requirements(tmp_path: Path) -> None:
    """Pip arg parser handles plain specs, extras, specifiers, and -r files."""
    req_file = tmp_path / "reqs.txt"
    req_file.write_text("requests>=2.28.0\n# comment\nflask[async]\n-e .\n", encoding="utf-8")

    args = ["urllib3", "click==8.1.0", "-r", str(req_file), "--upgrade"]
    candidates, skipped, installer_args = parse_pip_args(args)

    names = [c.name for c in candidates]
    assert "urllib3" in names
    assert "click" in names
    assert "requests" in names
    assert "flask" in names
    assert "-e ." in skipped
    assert installer_args == args


def test_parse_pip_args_skipped_specs() -> None:
    """Pip arg parser forwards unsupported specs (git+, http, local wheels) to skipped."""
    args = [
        "git+https://github.com/org/repo.git",
        "https://example.com/package.whl",
        "./local_pkg.whl",
        "-e",
        "../local_src",
        "-t",
        "/custom/target",
    ]
    candidates, skipped, installer_args = parse_pip_args(args)
    assert len(candidates) == 0
    assert len(skipped) == 4
    assert installer_args == args


def test_parse_npm_args_plain_scoped_and_skipped() -> None:
    """Npm arg parser handles name, name@range, @scope/name, and skips git/urls/aliases."""
    args = [
        "express",
        "lodash@^4.17.21",
        "@angular/core",
        "@angular/common@15.0.0",
        "npm:alias-pkg@1.0.0",
        "git+https://github.com/org/repo.git",
        "./local.tgz",
        "--save-dev",
    ]
    candidates, skipped, installer_args, is_bare = parse_npm_args(args)
    assert not is_bare
    cand_dict = {c.name: c.version_spec for c in candidates}
    assert cand_dict["express"] is None
    assert cand_dict["lodash"] == "^4.17.21"
    assert cand_dict["@angular/core"] is None
    assert cand_dict["@angular/common"] == "15.0.0"

    assert "npm:alias-pkg@1.0.0" in skipped
    assert "git+https://github.com/org/repo.git" in skipped
    assert "./local.tgz" in skipped
    assert installer_args == args


def test_parse_npm_bare_install() -> None:
    """Bare npm install is flagged as is_bare=True."""
    candidates, skipped, installer_args, is_bare = parse_npm_args([])
    assert is_bare
    assert len(candidates) == 0
    assert len(skipped) == 0

    _, _, _, is_bare_flags = parse_npm_args(["--save-dev", "--production"])
    assert is_bare_flags


# =============================================================================
# 2. Shell Safety Validation Tests (Windows & Security)
# =============================================================================


@pytest.mark.parametrize("metachar", ["&", "|", ";", "<", ">", "$", "`", "\n", "\r"])
def test_validate_shell_safety_rejects_metacharacters(metachar: str) -> None:
    """Reject candidate arguments containing shell metacharacters."""
    with pytest.raises(InvalidIdentifier, match="Prohibited shell metacharacter"):
        _validate_shell_safety(f"requests{metachar}evil")


@pytest.mark.parametrize("ctrl_char", ["\x00", "\x08", "\x1b", "\x7f"])
def test_validate_shell_safety_rejects_control_characters(ctrl_char: str) -> None:
    """Reject candidate arguments containing control characters."""
    with pytest.raises(InvalidIdentifier, match="Prohibited control character"):
        _validate_shell_safety(f"package{ctrl_char}name")


# =============================================================================
# 3. Decision Table Rules 1 to 6 (APP_FLOW F1, AC-08.1-08.3)
# =============================================================================


def test_decision_table_rule_1_invalid_identifier_exits_2(test_engine: Engine) -> None:
    """Rule 1: Any invalid candidate exits 2 without invoking installer."""
    # Prohibited shell metacharacter leads to InvalidIdentifier
    cmd_hook = f'"{sys.executable}" -c "import sys; sys.exit(0)"'
    code = run_install_wrapper(
        ecosystem=Ecosystem.PYPI,
        raw_args=["requests;calc.exe"],
        engine=test_engine,
        installer_cmd=cmd_hook,
    )
    assert code == 2


def test_decision_table_rule_2_not_found_blocks_even_with_force(test_engine: Engine) -> None:
    """AC-08.2: Any not_found candidate exits 20; installer NEVER invoked even with --force."""
    v = _create_db_verdict(
        test_engine,
        "missing-pkg",
        Ecosystem.PYPI,
        Resolution.NOT_FOUND,
        Tier.HIGH,
        "LIKELY_HALLUCINATED",
        score=0.92,
    )
    fake_cmd = f'"{sys.executable}" -c "import sys; sys.exit(0)"'

    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["missing-pkg"],
            engine=test_engine,
            force=True,  # Even with --force!
            installer_cmd=fake_cmd,
        )
        assert code == 20

    # Verify 'cancelled' feedback was recorded
    assert v.id is not None
    fb_repo = FeedbackRepository(test_engine)
    feedback_rows = fb_repo.get_by_verdict_id(v.id)
    assert len(feedback_rows) == 1
    assert feedback_rows[0].action == "cancelled"


def test_decision_table_rule_3_pipeline_error_treated_as_review(test_engine: Engine) -> None:
    """Rule 3: Pipeline error treated as REVIEW; non-interactive blocks with 20."""
    with patch(
        "falcon.cli.install_wrapper.run_check",
        side_effect=ModelNotAvailable("Model A missing"),
    ):
        code = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["some-pkg"],
            engine=test_engine,
            json_output=True,  # Implies non-interactive
        )
        assert code == 20


def test_decision_table_rule_4_high_risk_blocks_and_force_proceeds(test_engine: Engine) -> None:
    """AC-08.1: HIGH risk resolving package blocks (exit 20); --force proceeds."""
    v = _create_db_verdict(
        test_engine,
        "anomalous-pkg",
        Ecosystem.PYPI,
        Resolution.RESOLVES,
        Tier.HIGH,
        "ANOMALOUS_RESOLVING_PACKAGE",
        score=0.995,
    )
    fake_cmd = f'"{sys.executable}" -c "import sys; sys.exit(0)"'

    # Without --force -> blocked (exit 20)
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code_blocked = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["anomalous-pkg"],
            engine=test_engine,
            force=False,
            installer_cmd=fake_cmd,
        )
        assert code_blocked == 20

    assert v.id is not None
    fb_repo = FeedbackRepository(test_engine)
    rows = fb_repo.get_by_verdict_id(v.id)
    assert len(rows) == 1
    assert rows[0].action == "cancelled"

    # With --force -> proceeds (exit 0) and records 'overridden'
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code_forced = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["anomalous-pkg"],
            engine=test_engine,
            force=True,
            installer_cmd=fake_cmd,
        )
        assert code_forced == 0

    rows_after = fb_repo.get_by_verdict_id(v.id)
    assert len(rows_after) == 2
    assert rows_after[1].action == "overridden"


def test_decision_table_rule_5_review_non_tty_and_interactive(test_engine: Engine) -> None:
    """Rule 5: REVIEW package in non-interactive blocks (exit 20) unless --yes."""
    v = _create_db_verdict(
        test_engine,
        "review-pkg",
        Ecosystem.PYPI,
        Resolution.RESOLVES,
        Tier.REVIEW,
        "SUSPICIOUS_RESOLVING_PACKAGE",
        score=0.96,
    )
    fake_cmd = f'"{sys.executable}" -c "import sys; sys.exit(0)"'

    # Non-interactive without --yes -> blocks (exit 20)
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["review-pkg"],
            engine=test_engine,
            json_output=True,  # non-interactive
            installer_cmd=fake_cmd,
        )
        assert code == 20

    # Non-interactive with --yes -> proceeds (exit 0)
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code_yes = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["review-pkg"],
            engine=test_engine,
            yes=True,
            json_output=True,
            installer_cmd=fake_cmd,
        )
        assert code_yes == 0

    # Interactive with prompt declining ('n') -> exit 21
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        with patch("sys.stdin.isatty", return_value=True):
            with patch("builtins.input", return_value="n"):
                code_declined = run_install_wrapper(
                    ecosystem=Ecosystem.PYPI,
                    raw_args=["review-pkg"],
                    engine=test_engine,
                    installer_cmd=fake_cmd,
                )
                assert code_declined == 21


def test_decision_table_rule_6_low_proceeds_and_propagates_exit_code(test_engine: Engine) -> None:
    """AC-08.3: LOW resolves package proceeds, propagates exit code, records feedback."""
    v = _create_db_verdict(
        test_engine,
        "safe-pkg",
        Ecosystem.PYPI,
        Resolution.RESOLVES,
        Tier.LOW,
        "NO_ANOMALY_SIGNALS",
        score=0.1,
    )
    fake_cmd_success = f'"{sys.executable}" -c "import sys; sys.exit(0)"'
    fake_cmd_failure = f'"{sys.executable}" -c "import sys; sys.exit(42)"'

    # Successful installer execution (exit 0) -> records 'installed' feedback
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["safe-pkg"],
            engine=test_engine,
            installer_cmd=fake_cmd_success,
        )
        assert code == 0

    assert v.id is not None
    fb_repo = FeedbackRepository(test_engine)
    rows = fb_repo.get_by_verdict_id(v.id)
    assert len(rows) == 1
    assert rows[0].action == "installed"

    # Failing installer execution (exit 42) -> exit code propagated, NO feedback written (F6.3)
    with patch("falcon.cli.install_wrapper.run_check", return_value=v):
        code_fail = run_install_wrapper(
            ecosystem=Ecosystem.PYPI,
            raw_args=["safe-pkg"],
            engine=test_engine,
            installer_cmd=fake_cmd_failure,
        )
        assert code_fail == 42

    # Still only 1 feedback row
    assert len(fb_repo.get_by_verdict_id(v.id)) == 1


def test_bare_npm_install_passthrough(
    test_engine: Engine,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Bare npm install prints notice and invokes installer directly."""
    fake_cmd = f'"{sys.executable}" -c "import sys; sys.exit(0)"'
    code = run_install_wrapper(
        ecosystem=Ecosystem.NPM,
        raw_args=[],
        engine=test_engine,
        installer_cmd=fake_cmd,
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "Notice: PASSTHROUGH_NO_CANDIDATES" in captured.out
